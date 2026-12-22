---
name: pr-loop
description: Loop over the PR queue until the user has nothing left that only he can do — first the moves that need no permission (merge his own fully-approved PRs, answer small named review requests, realign his DIRTY branches), then the rest presented for a go-ahead, one at a time — or, for several, analysed by background agents and handed back as one digest, so the user is interrupted only when the proposals are ready and when the work is done. Takes the numbers to work and a batch size; approved work runs in parallel worktrees.
---

# PR loop

Resolve `<PLUGIN_ROOT>` and host-specific questions from
`<PLUGIN_ROOT>/refs/runtime.md` before running commands.

## The goal

**The user has nothing left on his plate that only he can do.**

Not "every PR merged" — most of the queue is waiting on other people and will
still be waiting when this skill finishes. The target is the subset that is his
move, driven to zero: merged, answered, realigned, or handed back to him as a
decision he has actually made.

**Done when** every PR he is involved in is in one of three states:

1. settled — merged, or answered and the ball is demonstrably somebody else's;
2. waiting on a named person who is not him;
3. waiting on him, and he has been told so in a line he has read.

State 3 counts as done. A PR needing him to finish unfinished work, mark a draft
ready, or chase a reviewer is not a failure of this skill — leaving him to
discover it later is.

**Not done** while any PR is his move and he has not been told: an approved PR
nobody merged, a `DIRTY` branch, a review request sitting on him, a
`CHANGES_REQUESTED` he never answered.

## The mandate

Apply the global and repository merge instructions first, per `refs/runtime.md`.
A mandatory confirmation immediately before each merge overrides Lane A and
previous batch approval; a detached process returns `needs-input` instead.

Read the numbers, batch size and scope note from the user's invocation text.
The invocation mechanism is host-specific; the meaning is identical everywhere.

| what he typed | what it means |
|---|---|
| `1145,1128,1059` (`#` optional) | **the working set**: exactly those, **in that order**, and then stop. No other PR is read, merged, answered or realigned — including by Lane A |
| `batch=N` | N > 1: Lane B runs in background and comes back as one digest (`refs/batch.md`). Clamped to **1..20**; at most four agents run at once |
| anything else | a scope note, not a filter — say back how you read it |

**Default `batch=1`.** One at a time is the shape that costs nothing when he
says no; `batch` is him saying *"I have already decided, spend the reads — and
leave me alone until they are in"*. Several rows picked on the desk arrive as
a batch of that size: the desk does not ask.

**A named working set narrows Lane A too.** Invoking `pr-loop` with `1145` means that PR
and no other: an approved PR of his elsewhere in the queue is not touched,
and the closing report says so rather than pretending the queue was drained.

**From an attached desk click**, the request record supplies `ns` and `batch`
with the same meaning as the typed list; the desk chat starts this loop in a
child session (`refs/runtime.md`, *Loop sessions*) and the child executes it,
and publish the operation JSON with `chatdesk.py result` (git-desk skill) —
with `batch` > 1, park it first and publish at the digest (`refs/batch.md`).

**In loop-session mode** — the brief says so when the desk chat started this
session for the loop (`refs/runtime.md`, *Loop sessions*). This chat is the
attached chat for this loop: questions, digest and go-aheads happen here.
When the brief carries a request, the desk chat already parked it: park it
again first, with the desk chat's session id from the brief as `--session`
and `--runner "$CLAUDE_CODE_SESSION_ID"` (Codex: `$CODEX_THREAD_ID`), so the
desk's ↗ leads here; close it with `chatdesk.py result`/`fail` under the same
`--session`, and park it again the same way when a batch goes back to
background.

**From a detached desk button**, the launch prompt supplies `ns` and `batch`.
`ns` is the rows he picked by hand and means what the typed list means. Do not
re-ask which ones. This is a one-shot process: execute only actions already
authorized by the skill and launch prompt, return `needs-input` for every
further decision, and finish with the structured operation JSON requested by
the prompt. Never wait for chat input.

## The loop

Two lanes, in order, and Lane A **iterates to a fixed point** before Lane B
starts:

```
repeat:
    read the queue fresh
    do every A1, A2, A3 that qualifies
until a full pass changes nothing
then Lane B, one PR at a time (or one background batch and its digest)
report against the goal
```

The iteration is not ceremony. Lane A's own actions change the queue: merging a
PR can bring a stacked one from unmergeable to mergeable, realigning a branch can
turn it into an A1, and a merge into the base can put a second PR into conflict.
One pass leaves work on the table that the same pass created.

**A pass is ONE command**, not a `gh` call per PR:

```bash
python3 <PLUGIN_ROOT>/server/lane_check.py --repo <owner/repo> [--ns 1145,1128]
```

It re-reads the provider fresh (through the shared disk cache, so a running
desk and the loop pay for one search, not two) and runs the desk's own
verdict engine on every row, gates included. Read the result, not the fields:

- `lanes.A1` / `lanes.A3` — the candidates, gates already checked on facts
  read this pass; act on them (minus the veto list);
- `fixed_point: true` — a pass that found nothing: Lane A is done;
- `--ns` narrows the pass to the working set, and `not_in_queue` names the
  numbers it could not see;
- **`lanes.A2` is always empty by design**: an A2 needs the review body read
  and its premises verified — that is your work. Its candidates sit in the
  `asks` rows whose `todo` is `answer the review`.

Stop iterating when a pass finds nothing — never on a count of passes. The
per-PR commands under *Reading the state* are the fallback for when the
script cannot run, not the pass.

**Lane A is the work the user delegated by invoking this skill**: do it, report
it, do not ask. **Lane B is everything else**, presented one PR at a time.
Invoking this skill IS the authorisation for Lane A — that is the whole point of
it being a separate, explicitly-invoked skill. It is not authorisation for
anything outside the three operations below.

**A veto on the grid outranks the lane.** `pr-triage` shows an `autorun` column
precisely so the user can say "not that one" before anything runs. If he did,
that PR is Lane B no matter how cleanly it passes A1's gates — and if the grid is
older than the queue, re-read the fields rather than trusting its cells: an
approval can have landed, or fallen, since it was printed.

**Entered from `pr-triage`, the veto is already collected** — that skill asks its
one question before handing over, and its answer is the exclusion list. Do not
ask again: a second confirmation turns a mandatory handover back into the manual
driving the split was meant to end.

**Invoked with no arguments and no grid, there is no veto.** Take the queue as it stands
and say, in one line before acting, which PRs Lane A is about to touch. Same
information as the `autorun` column, arriving a moment later. Never refuse to
start for want of a triage: this skill reads the queue itself on every pass by
design, and a desk hands it the rows already read.

**When in doubt about a lane, the answer is Lane B.** Getting a PR wrong
unattended costs more than one question.

## Reading the state

`lane_check.py` applies every rule below deterministically — read them to
understand a verdict, not to re-derive one. The per-PR commands at the end
are the fallback for a host where the script cannot run.

`pr-triage` carries the full field semantics. The gates this skill needs before
it may act:

- **`isDraft` overrides everything.** A draft is not waiting on reviewers and
  cannot be merged. Lane A never touches a draft except to realign it.
- **An approval counts only on the current head** — read `commit_id`, not
  `state`; a `DISMISSED` entry counts for nothing.
- **CODEOWNERS decides whose approval is required**; a standing request from a
  non-codeowner is a courtesy and does not block protection.
- **`CHANGES_REQUESTED` is sticky.** Read the timeline for whose turn it is; if
  the user's own comment is the last event, he has already answered and there is
  nothing to do.
- **`CLEAN` means nothing on an unprotected base** — read `baseRefName`.

Fallback only — the script answers all of this in one pass:

```bash
gh pr view <n> --json isDraft,baseRefName,mergeStateStatus,reviewDecision,reviewRequests,reviews,assignees,author,headRefOid \
  --jq '{draft:.isDraft,base:.baseRefName,merge:.mergeStateStatus,dec:.reviewDecision,
         pend:[.reviewRequests[].login],revs:[.reviews[]|"\(.author.login):\(.state)"],
         assg:[.assignees[].login],author:.author.login,sha:.headRefOid[0:9]}'
gh api repos/<owner/repo>/pulls/<n>/reviews --jq '.[]|"\(.user.login) \(.state) commit=\(.commit_id[0:9])"'
```

## Release-train repositories

A repository whose CLAUDE.md carries the line `release-train: yes`
(`grep -qx`) has one judge, the user, and its default branch moves only
through the `release` skill. Three things change there, nothing else:

- **Lane A never merges.** A PR that passes A1 is ready, not mergeable: it
  waits for the next release. His own finished PR is a Lane B row proposing
  the `release` label.
- **Approving is labelling.** On a collaborator's PR the approval and the
  label go together, under one go-ahead; on his own PR, only the label. His
  label is the verification too, so a `needs-verification` goes with it:

  ```bash
  gw pr review <n> --approve --commit <head>
  gw pr edit <n> --add-label release
  gw pr verified <n> --sha <head>
  ```

- **Fix and approve, instead of requesting changes.** On a collaborator's PR,
  when the proposal would be `--request-changes` and the change is one you can
  name line by line, the proposal is that he makes it himself:

  ```bash
  git fetch origin +refs/pull/<n>/head:refs/remotes/pr/<n>
  git worktree add <repo>/.claude/worktrees/pr-<n> --detach pr/<n>
  # the change, committed: the repo's commit hook runs here
  git -C <repo>/.claude/worktrees/pr-<n> push origin HEAD:<head-branch>
  gw pr comment <n> --body-file <f>
  gw pr review <n> --approve --commit <new head>
  gw pr edit <n> --add-label release
  git worktree remove <repo>/.claude/worktrees/pr-<n> --force
  ```

  The commit is his, so the author sees exactly what changed; the comment is
  the change request in the past tense, what was changed, where and why, which
  is how the author learns it for the next PR. A push the service refuses (a
  fork that does not allow edits by maintainers) falls back to
  `--request-changes` with the same text. A design call, or anything wider
  than the named lines, stays a request: the PR is the author's work. The
  **Proposta** line says which it is: *correggo io e approvo* or *chiedo
  modifiche*.

# Lane 0 — desk orders

Before Lane A, read `orders` in
`~/.local/state/git-workflow/<owner>__<repo>.json`. Each `"status": "pending"`
entry is a decision the user already took in the git desk: the
pr-analyze block was shown to him and he clicked go — with an optional
instruction typed in. That click is the authorization, like invoking this
skill is for Lane A: execute the order first, without re-asking.

- An empty or `vai`/`ok` instruction means execute `propose` as it stands;
  any other text refines or overrides it — the user's text wins.
- The operation follows the same rules as its Lane A/B counterpart (A2
  discipline for answers, A1 gates re-checked fresh before any merge, A3
  rules for realigns). An order never widens beyond what it names.
- When done, set the order's `status` to `"done"` plus a one-line `report`;
  on failure `"failed"` with why. An order needing a decision its instruction
  does not cover goes to Lane B and is marked `"needs-input"`.

# Lane A — no permission needed

Three operations, on the user's own PRs only. Everything else is Lane B.

## A1. Merge his own fully-approved PRs

**An `n` in this pass's `lanes.A1` has already passed all five gates on facts
read this pass** — plus the assignee rule and the base's push restriction,
which the engine also reads. Merge it; do not re-derive the gates by hand.
They are listed here as the definition, and as the checklist for a fallback
run without the script.

All of these, checked fresh, or it is not an A1:

1. `author.login == @me`, and the assignee is the author — the merge belongs to
   the assignee, which is why this never extends to anybody else's PR;
2. `isDraft == false`;
3. `reviewDecision == "APPROVED"`, zero standing `reviewRequests`, no
   `CHANGES_REQUESTED`, no comment-only answer left unanswered, and **no
   approval carrying a body** — an approval that says something may be a
   change request filed under the wrong button, so it is read, never merged
   unattended;
4. every approval on the **current head**;
5. `mergeStateStatus == "CLEAN"` on a **protected** base;
6. no `needs-verification` label still on the PR: the verifying pass removes
   it and records the tested SHA (the protocol below), and only a SHA equal
   to the current head proves it — a push past it leaves the code unverified.
   A PR verified under the old regime is proved instead by his successful
   report on the current head, which a later failed or blocked one voids.

Squash when the branch carries fixups or merge commits, delete the branch, then
verify the linked issues actually closed.

```bash
gw pr merge <n> [--squash] --delete-branch
```

It reads the PR back and reports the state of every issue the body closes,
so the merge and its traceability come back in one answer. `gh pr merge` is
GitHub's own verb and does not exist on Forgejo — this lane runs unattended
on both.

**Never merge a PR the user did not author**, whatever its state, and never merge
one failing any of the five — report it as a Lane B row instead. An order to
drain the queue selects which mergeable PRs to merge; it does not make an
unmergeable one mergeable.

If a merged PR closed no issue because none was linked, say so — the traceability
gap survives the merge.

## A2. Answer a small, named review request

Autonomous only when the reviewer did the thinking for you. All four:

- the ask is **named**, not inferred — the reviewer wrote the replacement, or the
  change is one obvious edit in one place;
- it is **local**: one function or one file, no new abstraction, no new
  dependency, no test rewritten;
- it does **not change the design or the scope** of the PR;
- its correctness is **checkable now**, by the narrowest test plus the linter.

The model is a reviewer saying "these three lines can be one, here it is". The
counter-model is a reviewer reporting a symptom that needs analysis before anyone
knows what the fix is — that is Lane B, however short the eventual patch.

**Verify the premises before accepting.** A reviewer's reasoning is a claim like
any other: go read the function his argument rests on. Accepting a wrong
simplification autonomously is the one way this operation does damage. If a
premise does not hold, do not implement and do not argue in a vacuum — move the
PR to Lane B with what you found.

**The answer goes in the comment or in the thread.** The body may be
rewritten when the approach really moved and it no longer says what lands
(`gh pr edit <n> --body-file <f>`). Before rewriting, check whether it would
make existing review comments read as nonsense — a reviewer quoting a
sentence that disappears, an objection to text no longer there. If it
would, tell the user before editing; otherwise edit it and say so in the
comment.

Then: implement, run the narrowest check plus the linter, push, and answer in the
thread. Quote the reviewer's own sentence as a blockquote with a permalink to the
review — a review body has no thread of its own, so without the quote nobody can
tell what the answer answers. Re-request the review once, on the push that
answers it.

```bash
gh api repos/<owner/repo>/pulls/<n>/reviews --jq '.[]|{id,user:.user.login,state}'   # for the permalink id
gw pr comment <n> --body-file <f>
gw pr edit <n> --add-reviewer <login>
```

**Weigh the dismissal cost first and say it in the comment.** With
`dismiss_stale_reviews` on the base, the push drops every approval the PR had. On
a PR that is otherwise ready that is a real cost — but a PR that owes a change
cannot merge either, so make the change, then say plainly in the comment that the
approvals fell and nothing they approved has moved. Nobody should have to work
out why their approval vanished.

Answer inline comments **inside their own thread**, so the answer sits next to
the line and the reviewer can resolve it:

```bash
gh api repos/<owner/repo>/pulls/<n>/comments --jq '.[]|{id,path,line,user:.user.login,body}'
gh api repos/<owner/repo>/pulls/<n>/comments/<comment_id>/replies -f body="..."
```

**One comment per round.** If you already replied and then pushed more, extend
it with `gh pr comment <n> --edit-last` rather than stacking a third telling.

## A3. Realign his DIRTY branches

**Merge the base in. Never rebase, never force-push.** "Update the PR", a
`DIRTY`/`CONFLICTING` state, or any wording about realigning means GitHub's
"Update branch": `git merge origin/<base>`, in a throwaway worktree so the user's
tree stays put.

`lanes.A3` carries only the DIRTY branches whose `conflict_kind` a model
already inspected and wrote as `mechanical`; every other DIRTY row is `asks`.
When you inspect one, write `conflict_kind` under `prs.<n>` in the desk state
(`mechanical` or `substantive`, pr-triage §10) together with the row's
`model_keys.conflict` as `conflict_key` — the next pass reads it only while
that exact head/base pair still stands and the row classifies itself.

Read the conflict before deciding it is an A3:

```bash
git fetch origin +refs/pull/<n>/head:refs/remotes/pr/<n>
git merge-tree --write-tree --name-only pr/<n> origin/<base> | tail -6
```

- **A shared changelog, version or lock file** — mechanical, keep both sides in
  the file's own order. This is the common case and it is pure A3.
- **Two sides appending to the same place in a test file** — check the helper and
  test names on both sides; disjoint names mean keep both, and then run that
  whole file, including the tests that arrived from the base. That is the check
  that the resolution did not quietly break what just landed.
- **A conflict in a file the base itself rewrote** — **not** A3. Resolving it is
  design work, and if the base is still under review its shape will move and the
  resolution will be thrown away. Document it on the PR instead: what the
  textual conflict is, which incompatibilities the merge does *not* fix, and what
  it costs — then leave it `DIRTY` with the reason written down where the next
  person will find it. A stacked PR is the usual case.

**Resolve conflicts line by line, never by string index.** `s.index('=======')`
finds the marker inside an RST or Markdown underline — `==========` contains
`=======\n` at an offset — and silently eats a heading. Walk the lines with a
three-state machine on `<<<<<<< `, `=======`, `>>>>>>> ` and assert you ended in
the plain state.

Let the repo's own commit hook run: it is the linter and the suite, and its real
numbers are what you report. Only amend the merge commit's **message** with
`--no-verify`, and only while it is still unpushed. Then a plain push.

```bash
git worktree add <repo>/.claude/worktrees/pr-<n> --detach pr/<n>
cd <repo>/.claude/worktrees/pr-<n> && git merge origin/<base> --no-edit
# resolve, git add, git commit --no-edit          <- hook runs flake8 + suite here
git commit --amend --no-verify -m "Merge branch '<base>' into <head-branch>"
git push origin HEAD:<head-branch>
git worktree remove <repo>/.claude/worktrees/pr-<n> --force
```

Verify the state actually changed — `DIRTY` should become `BLOCKED` or `CLEAN` —
and if the PR was approved, re-request and comment as in A2.

## Not Lane A, ever

- Any PR the user did not author.
- Reviewing, approving or requesting changes on anybody's PR.
- Merging on a non-protected base, or with a check failing.
- Force-pushing, or rewriting pushed history. A permission block on a
  force-push is the rule working, not an obstacle: stop, say why, hand the user
  the command.
- Opening issues, marking a draft ready, closing a PR, changing assignees on
  somebody else's PR.
- Rewriting the description of a PR the user did not author.
- Anything a reviewer asked for that needs a decision about design or scope.

## Between the lanes

Report Lane A as a table of what was done and the real check numbers, then say
what is left. If Lane A did nothing, say that too — it means the queue's
remaining work all needs him.

# Lane B — one PR at a time, or one batch

Ordered by who is blocked. For each, four lines and then stop — **as text,
never inside a code fence**: a fence reads as something to copy, flattens
the labels he is scanning for, and wraps long lines unreadably. Never the
English field labels (`problem:`/`history:`/`propose:`) and never alignment
indentation under a label — an indented continuation renders as code. A long
value is one plain paragraph after its bold Italian label.

(the fence below delimits the template — your output has no fence)

```markdown
**#<n>** — aperta da @<author>

**Problema** · <one line: what problem the PR solves and how>
**Storia** · <one line: reviews so far, whose turn, how long it has sat>
**Proposta** · <one line: exactly what you will do if he says go>
```

Ask `Procedo con questa proposta?`, then wait. `vai` / `ok` / `procedi` / `si`
means execute that proposal and move to the next PR without re-asking. Anything
else is a conversation about that PR: answer it, adjust the proposal, ask again.
Never present the next PR before the current one is settled — the whole point of
the format is that he holds one decision in his head at a time.

### With `batch=N`

Follow `<PLUGIN_ROOT>/refs/batch.md`: it is the protocol, this section only
says what is this loop's.

- **Lane A first, in background too.** One agent runs Lane A to its fixed
  point under this file's rules, scoped to the working set; its table is the
  digest's *Fatto da solo*. A merge the global rules make you confirm comes
  back as a *Pronte* line, never as a merge. Lane B's analyses start when it
  is back: its merges change the queue they would read.
- **One `pr-analyze` agent per Lane B PR**, read-only, on `opus`, named in
  the delegation call. Its `propose` is the digest line; its four-line block
  is what `dimmi di più` prints.
- **A mano** on a PR means a review that is a real design read, or a decision
  only he can take; say what to read first.

**A conversation about one does not hold up the others.** The clean `vai`
lines start immediately; the one he wants to discuss returns at the head of
the next digest. Otherwise the batch buys nothing.

### What can run in parallel, and what cannot

**This section is the rule for both loops. `issue-loop` points here and only
adds where an issue's file list comes from.**

**Never hand an approved batch straight to N agents.** Build the conflict graph
over the approved set, take its connected components, and run the components in
parallel while the members of one component run in sequence, in queue order —
never more than four agents at once.
Two items conflict when any of these holds:

- **they touch the same file** — here, intersect
  `gh pr diff <n> --name-only`; where there is no PR yet, the files the
  analysis names;
- **they are stacked** — one's `baseRefName` is the other's `headRefName`
  (`gh pr view <n> --json baseRefName,headRefName`); the chain is sequential
  base→head;
- **they meet on the same issue** — intersecting `closingIssuesReferences`;
- **one of them is a merge or a realign** (A1 or A3 here) on a base the other
  shares. A merge into the base invalidates every `mergeStateStatus` read a
  moment ago, so **a merge or a realign runs alone**;
- they would push the same head branch.

**Unknown means sequential.** Say the grouping before launching, one line per
group:

> gruppo 2 (sequenziale): #1145 → #1128, toccano entrambe
> `gnrpy/gnr/web/gnrbaseclasses.py`

Every agent that touches a working tree runs one worktree per PR, under
`<PLUGIN_ROOT>/refs/worktree-traps.md` — a shared stash stack,
`PYTHONPATH`, a per-agent scratch `GENRO_GNRFOLDER`, which test count is
worth reading. That file is the protocol; every one of its entries bites
harder with several agents at once.

### When another loop is open

The graph above sees one loop's items; other loops of this repository may be
at work in other chats. **This section too is the rule for both loops.** Every
command takes the loop's own key (`git-desk` → *The loop's key*):

- **Before picking from the queue** — never needed for numbers he named:

  ```bash
  python3 <PLUGIN_ROOT>/server/claims.py list --repo <owner/repo> --loop <loop-key>
  ```

  Leave out the rows it names: another loop has them.
- **Before starting an approved item**, claim what it will touch: the files of
  the conflict graph, `#<issue>` for each issue it closes, `base:<branch>` for
  a merge or a realign, Lane A's included:

  ```bash
  python3 <PLUGIN_ROOT>/server/claims.py take --repo <owner/repo> --loop <loop-key> \
    --n <n> path/one.py path/two.py '#1145'
  ```

  `ok: false` names the loop, the item and what they share, and claimed
  nothing: **do not start the item**. Go on with the others and take again each
  time one of yours finishes, never polling. Still refused when nothing else is
  left: report it, `#1128 in attesa: #1145 dell'altro loop tocca lo stesso
  file`, as an item not started.
- **When the item is over** — merged, PR open, failed —
  `claims.py release … --n <n>`. An item longer than two hours takes again to
  renew. Closing the request releases whatever is left.

Unknown files stay sequential across loops too: an item that cannot name them
starts only when `list` shows no claims. Four agents is each loop's ceiling, so
two loops are up to eight.

### When one of them fails

Each agent returns `{n, status: ok|failed, what, why}`. The report is **per
item, never aggregate** — there is no "batch completato" line: four items with
one failure is three successes and one failure, said in four rows. A failure
does not stop the others, but inside a **sequential** group it aborts the rest
of that group, reported as *"#1128 non tentata: #1145 è fallita"*.

**`basta` / `stop` / `per ora ok` ends the lane, and that is a normal ending.**
Go straight to Closing with what stands: what Lane A did, what was settled in
Lane B, and — the part that makes stopping halfway clean — **the PRs never
reached, in queue order**, so picking this up later starts where it left off.
An unanswered proposal counts as the same thing: do not keep pushing the queue
at him.

### `verify it` — the agent's PR gets a second pair of eyes

A PR labelled `needs-verification` was written by an agent under his login.
The proposal is the plan `pr-analyze` returned (`plan`, numbered steps),
shown in full as the **checklist he is approving** — he reads what will be
tried and what must be seen, and he can strike or add a line before the go.

**When the plan has an instance step, ask which instance before the go**, in
the same question: the candidates come from the repo's launch recipe
(worktree-traps.md, "Serving the instance from a worktree"); with none
listed, ask him to name one. The plan is not runnable until he has answered,
and the answer is written into the instance step. Never start on the
instance he has running.

On a go-ahead, hand the plan to a **fresh agent** (runtime.md, background
delegation) — never the session that wrote the PR, never this one's context —
working in its own worktree on the PR head:

1. record the worktree's tested SHA (`git rev-parse HEAD`) before running the
   plan; serve the chosen instance from the worktree per the recipe, prove
   the served code is the worktree's, and point the browser at that URL
   only; then run every step in order and record its outcome. A step that
   cannot be run is not passed; a UI step without a launch recipe is
   `BLOCKED`, said as such;
2. prepare the English report as the checklist with one line per step —
   the step as approved, its outcome, and for a UI step what was actually
   seen — plus the SHA and port served, and the instance name. End with exactly
   `Verification result: PASS` only when every step passed and the PR is fit
   to merge; otherwise use `Verification result: FAIL` or
   `Verification result: BLOCKED`. These lines carry no author/tool attribution;
3. the report goes to the conversation and to the desk (`prs.<n>` in the
   state file), never to `pulls/<n>/reviews`: the regime only fires where
   nobody else reads the PR, so a review posted under the login that authored
   it would be the user signing his own work. Publish it on the service only
   when he explicitly asks for one;
4. on `PASS`, close the pass by removing the label and recording the tested
   SHA, in one verb:

   ```bash
   gw pr verified <n> --sha <tested SHA>
   ```

   Always pass the tested SHA explicitly, even if the PR moved during the
   run: the engine compares it with the head, so a push past it asks for the
   run again. Re-read the current head after recording; a different head
   still needs verification. Approving and merging stay forbidden in a
   verification session. `FAIL` or `BLOCKED` leaves the label where it is and
   verification outstanding: report the findings and let the user decide.

With the SHA recorded on the current head, the proposal is the merge in its
own Lane B turn, quoting the report's conclusion. A failed step is a finding,
not a fix. A recorded SHA the head has moved past never proves a pass.

`propose` must be a single concrete action, not a menu: *approve with a note
about X*, *request changes on the CI failure*, *answer the reviewer that the
traceback is outside the diff and open an issue for the real finding*. If you
cannot compress it to one line, you have not finished analysing it.

Say plainly when a proposal is not yours to execute — marking a draft ready,
merging somebody else's PR, assigning an issue somebody else holds. Those rows
end with what he should do, and you move on.

## Verifying before you propose

Read `<PLUGIN_ROOT>/refs/pr-verification.md` and run the checks that apply. It
is the shared verification contract for `pr-loop` and `pr-analyze`; keep the
rules there rather than duplicating them here. `pr-verification-WHY.md` beside
it holds the case behind each check — every one was learned by getting it
wrong — and is what you read when a check looks skippable.

## Two PRs, one file

Work out which hunk is duplicated and which parts are complementary before
recommending anything. The common pattern is two halves of the same bug at
different levels of the same call path, plus one small hunk both authors wrote
independently.

Compare hunk positions before claiming a conflict: three PRs in one 4000-line
file, hundreds of lines apart, do not conflict, and saying so is worth as much as
finding one that does. A modify/delete pair, on the other hand, always conflicts
however small the modification.

Then: let the smaller, already-approved one land first, and say in a comment on
the other what the rebase will do and which version of the shared hunk wins and
why. That comment is worth more than the review itself, because it stops the next
reviewer working out the overlap from scratch.

**A question addressed to somebody who is not a reviewer is a question nobody
will answer.** When a PR is parked on a decision, check that the person who owns
the decision is actually on the PR — and reach them where they are.

## Writing what you post

English, in the repo's voice, no AI or tool attribution anywhere — not in
reviews, comments, commits, PR bodies or issues.

Use `--body-file`; bodies contain backticks, code blocks and tables that shell
quoting will mangle.

Lead with what the PR gets right and name the design choice that was correct —
not as decoration, but because a reviewer who has clearly understood the intent
gets his objections taken seriously. Then the objection, with `file:line`
evidence and, where it is small, the exact replacement line.

Say what you did **not** verify, in its own line. A review that silently implies
a browser pass it never did is worse than one that names its own perimeter.

Choose the state by consequence, not by how much you found:

- a one-line fix to something that makes the feature unreachable, or a red CI
  traced to this PR's own delta — `--request-changes`: cheap to fix, expensive
  to ship;
- a correct change with a wide, documented, opt-out-able behaviour change — a
  `--comment` with the question, not a block;
- a test-hygiene problem on correct production code — approve with the note.
  Blocking correct work over a fixture is disproportionate.

```bash
gh pr review <n> --approve         --body-file <f>
gh pr review <n> --request-changes --body-file <f>
gh pr review <n> --comment         --body-file <f>
gh pr view <n> --json reviewDecision,mergeStateStatus,reviews    # a body-file typo fails quietly
```

**Findings you will not fix here belong in an issue, not in a review body.** A
paragraph in a thread is lost by the next push; an issue survives. Open it with
the mechanism, the line references, and — the part that saves the most time — the
things you checked that turned out *not* to be true, so nobody re-investigates
them.

**Record a withdrawn review request.** Dropping a reviewer is fine when the code
has been read by somebody and the request has sat untouched, but a reviewer who
finds his request silently gone learns to stop trusting the queue. Comment saying
who was dropped, since when, and who has approved in his place.

```bash
gh api repos/<owner/repo>/issues/<n>/timeline \
  --jq '.[]|select(.event=="review_requested")|{at:.created_at,who:.requested_reviewer.login}'
gh pr edit <n> --remove-reviewer <login>
```

On a PR with no review at all, dropping the reviewer means the code goes in
unread. Do not propose it; the PR needs a reviewer who will answer.

## Corrections

When new evidence flips a verdict you already gave — an approval that becomes a
question, a "keep my version" that becomes "keep theirs", a queue picture that
was wrong because a field went unread — say so plainly in one sentence and
correct the public record too, with a comment on the PR. A stale plan left
standing in a thread will be followed by somebody.

## Closing

Report against the goal, not as a diary of what you did.

1. **What Lane A settled** — a table, with the real check numbers, and which
   issues closed with each merge, naming any merge that closed none.
2. **What is waiting on somebody else** — grouped by person, not by PR, so he can
   chase one name instead of re-reading a list.
3. **What is still his** — the only part that matters. Each with the one action
   it needs. If this list is empty, say so plainly: nothing is left on his plate.

If Lane A did nothing on its first pass, say that too — it means everything
remaining needed him, which is itself the answer to "do I have anything to do".

Never close with a PR silently unaccounted for. Every PR that entered the loop
appears in exactly one of the three lists, including the ones you deliberately
left alone and why.

## Publish to the review desk

**The desk must react to what the loop does.** After every action that
changes the queue — a merge, an answered review, a realign — and again at
the end of the loop:

- **do not touch `grid` or `chase`** — they are the desk's, and a merged PR
  leaves the provider queue, so the desk drops its row by itself on the next
  read. What a settled PR leaves behind is at most a name in a chase message,
  and the next pr-triage press rewrites those;
- refresh `analysis`/`next` for what moved, and put the full text of any
  review drafted but not sent in that PR's `draft` key;
- one feed line per action (`notify.py`), in plain words;
- **say which PRs you are on, before you start on them**, so the desk puts the
  needle on those rows instead of leaving the user to read the feed, and close
  the loop's request when it ends:

```bash
python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> --loop <loop-key> \
  --pr <n> --working "cosa stai facendo su questa, in una riga"

python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> --loop <loop-key> \
  --batch 1145,1128,1059 --working "in parallelo, un worktree per PR"

python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> \
  --done <loop-key> "2 merge (#1145 #1059), 1 riallineo (#1102), 1 fallita (#1128: conflitto in un file che la base ha riscritto)"
```

**The semantics of those flags** — why a batch marker is a set, why marking one
member refines it instead of collapsing it, why the loop closes ONE request
however wide its batches, and when `--failed` is the wrong word — are in
`<PLUGIN_ROOT>/skills/git-desk/SKILL.md` → *Rows and requests*, *Say which rows you are on* and *Close the request when you are
done*. That file is the protocol; this
one only uses it.

## How to talk about the lanes

"Lane A" and "Lane B" are this file's internal names — the user should
never have to decode them. In chat, in feed notifications and in reports
say what they are: *azioni automatiche* (i merge delle tue PR approvate, le
risposte banali, i riallinei — fatte da solo) and *le PR che richiedono te,
una alla volta*. Use the lane names only when the user uses them first.
