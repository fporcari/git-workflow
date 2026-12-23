---
name: issue-loop
description: Work the open issues in a loop — take the most urgent, analyze it in a fresh agent, propose it in four lines, and on a go-ahead fix it in a worktree and open the PR, then the next until the user says stop. Takes the numbers to work and a batch size — several are analysed by background agents and handed back as one digest, so the user is interrupted only when the proposals are ready and when the PRs are open; `bugfix` does the same for every eligible bug and builds all the approved PRs after one single go-ahead. Notifies the review desk at every step.
---

# Issue loop — the most urgent one, then the next

Resolve `<PLUGIN_ROOT>` and host-specific questions from
`<PLUGIN_ROOT>/refs/runtime.md` before running commands.

Conversation in Italian; everything persisted (commits, PRs, code, comments)
in English. **NO AI/tool attribution anywhere** — contractual obligation.

## The shape: a loop, until he says stop

```
read the mandate from the invocation text
build the candidate list, unless he named the numbers
repeat:
    take the next BATCH (default 1) off the list
        (bugfix: the whole eligible bug set, in one go)
    analyze them in parallel, in fresh agents (several: in background)
    propose them (several: one digest), and wait for one answer covering all
    for the approved ones: claim, fix, open the PR
until he says basta, or the list is empty
report against what was done and what remains
```

It is a **loop**, not a run: it never promises to reach the bottom of the
queue. Stopping halfway is a normal ending, and what was not reached is
listed rather than lost.

**Never analyze ahead of the proposal.** Analysing every candidate and then
asking him to pick throws most of those reads away; one analysis per proposal
costs what the user actually accepts. A batch is the exception he asked for
explicitly, and it is opt-in for exactly that reason — `bugfix` (Step 2b)
included.

**Autonomy**: analysis is read-only and free. Branches, commits and PRs are
approved by the go-ahead on that issue — that word is the gate, whether it
covers one issue, four, or the whole bug set of `bugfix` (Step 2b). A merge is
never autonomous.

## Step -1 — The mandate

Read the numbers, batch size and scope note from the user's invocation text.
The invocation mechanism is host-specific; the meaning is identical everywhere.

| what he typed | what it means |
|---|---|
| `1145,1128,1059` (`#` optional) | **the working set**: exactly those, **in that order**, and then stop. Skip Step 0 entirely and do not rank — he already chose, his order wins |
| `batch=N` | N > 1: analysed in background and handed back as one digest (`refs/batch.md`). Clamped to **1..20**; at most four agents run at once |
| `mine` | restrict the candidate list to issues assigned to him |
| `bugfix` | **one via for the whole set of bugs** — see Step 2b. Analyse every eligible DEFECT, show all the plans, ask once, then open every approved PR in parallel |
| anything else | a scope note, not a filter — say back how you read it |

**Default `batch=1`**: one at a time is the shape that costs nothing when he
says no. `batch` is him saying *"I have already decided, spend the reads"* —
which is why it pairs naturally with a list of numbers, where no analysis
can be wasted.

Several rows picked on the desk arrive as a batch of that size: the desk does
not ask. More numbers than `batch` is fine — it works them a digest at a time.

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
`ns` is the rows he picked by hand and means exactly what the typed list
means: those, in that order, then stop. This is a one-shot process: execute
only actions already authorized by the skill and launch prompt, return
`needs-input` for every further decision, and finish with the structured
operation JSON requested by the prompt. Never wait for chat input.

## Step 0 — The candidate list, cheapest source first

Skip this entirely when he named the numbers. Otherwise, in order:

1. **A desk handed you `rows`** — use `shortlist` from that file: the numbers
   the desk already filtered (never looked at, nobody on it, no PR) and
   ordered newest first. Every one of them is a full row under `issues` in
   the same file, with a `cross` note saying whether a branch or a PR
   exists.
2. **`issue-triage` ran in this session** — use its batch.
3. **Neither** — build it yourself: the three reads the desk uses are cheap
   and need no model (`git ls-remote --heads origin` for branches,
   `is:issue is:open commenter:<me>` for what you have already looked at, the
   queue's `closingIssuesReferences` for existing PRs). Do NOT demand a
   triage first: it is the same data, and refusing to start costs more than
   the seconds those three reads take.

Drop the rows another open loop already has (`claims.py list`: `pr-loop`,
*When another loop is open*).

Then order them. When `issue-triage` has written `impact` (its resolution
order), `urgency` and `after` on the rows, that order is the queue: it
already honours the dependencies. Otherwise build it yourself, reading the
body and not the label: urgency bands 1) evidence of real damage
(traceback, crash, data loss); 2) blocks someone else; 3) everything else;
4) DOCS last — then move an issue after the ones it presupposes, duplicates
or shares a cause with. That ordering is the only thing here a model is
needed for — the filtering is not.

## Step 1 — Analyze the ones you are about to propose

Spawn one **issue-analyze** per issue in the batch, in virgin contexts
(read-only agents on `opus`, named in the delegation call — or a new chat when run manually), **all at once**: the
batch's whole latency win is here, not in the execution. Hand each the issue
number, the repo and the type; it follows
`<PLUGIN_ROOT>/skills/issue-analyze/SKILL.md` and returns the typed
verdict JSON, persisting it to the desk state. Notify:
`analisi #<n>: <one line>`. With `batch` > 1 the agents run in background, at
most four at once, and the chat ends its turn (`refs/batch.md`).

An analysis that comes back empty or failed does not sink the batch: propose
the others and say that one could not be read, with why.

**A heavy issue is read in a sub-chat, not in a subagent** (`refs/runtime.md`,
*Analysis sub-chat*). Heavy means WORKFLOW or HARD — work the user will want
to discuss, steer and carry on in a context of its own, which a subagent's
report cannot give him. **Hands-on** means the fix touches the UI (pages,
components, static JS/CSS — `webpages/`, `resources/`, `static/` on GenroPy)
or its `verify` asks for a browser pass or for tests to write or change:
work the user follows and steers on its own, issue by issue. Both get the
sub-chat, one per issue. Two moments, both automatic:

- **before the analysis** — the issue's desk record, even stale or
  incomplete, already says `phase` WORKFLOW or `size` HARD: start the
  sub-chat instead of spawning the subagent. Triage leaves both null, so this
  fires only on an earlier reading;
- **after the analysis** — a subagent's verdict comes back WORKFLOW or HARD,
  or hands-on: start the sub-chat with that verdict in its brief, so it is
  not bought twice.

EASY and MEDIUM single-phase issues that are not hands-on stay in the
digest, open decision or not: choosing between named options is one line of an answer, not a chat.
Notify `analisi #<n>: in sottochat`.

**Reuse a fresh verdict rather than buying it twice.** Before spawning, read the
issue's entry under the reuse contract in `issue-analyze` section 6. Only a
complete, fresh handover can skip that spawn; say which
(`#1145: uso l'analisi di 20 minuti fa`). Preserve its open decisions in the
proposal and eligibility checks. A missing, incomplete or stale record means
analyze it.

## Step 2 — Propose, then wait

Same block as `pr-loop`'s Lane B, because it is the same act — **as text,
never inside a code fence**: a fence reads as something to copy and flattens
the labels he is scanning. The format does not degrade in a batch, it repeats.

(the fence below delimits the template — your output has no fence)

```markdown
**#<n>** — <TYPE>, <age>, aperta da @<author>

**Problema** · <one line: what is actually broken or asked>
**Causa** · <one line: the verified root cause, or the gap>
**Proposta** · <one line: exactly what you will do if he says go>
```

`propose` is a single concrete action, never a menu. If it cannot be one
line, the analysis is not finished.

**With `batch=1`** (the default): print the block and wait. `vai` / `ok` /
`procedi` / `si` executes and moves on. Anything else is a conversation
about THAT issue.

**With `batch=N`**: the digest of `<PLUGIN_ROOT>/refs/batch.md`, one line per
issue, then one question. The block above is what `dimmi di più su #n` prints.
**In sottochat** lists the heavy and hands-on issues of Step 1, each with the link to its
sub-chat (or its card, when the app only let it be proposed): the
conversation about them happens there, not here. **A mano** keeps what is
left of heavy work he does by hand — a design still to make on an issue that
is not WORKFLOW or HARD, an assignment that belongs to the Owner — offered as
a dedicated `issue-work` session, never started. The fix agents of Step 4 run
in background too, and the second digest is the PRs they opened.

**A conversation about one does not hold up the others.** The clean `vai`
lines start immediately; the one he wants to discuss returns at the head of
the next digest. Otherwise the batch buys nothing.

Say plainly when a proposal is not yours to execute: an issue somebody else
holds (never touch it), a WORKFLOW-sized one that needs phases rather than a
PR, a new issue whose assignment belongs to the Owner. Those end with what he
should do, and you move on.

## Step 2b — `bugfix`: one via for the whole set

Asked for explicitly (`bugfix`, or "un via unico", "fai le PR di tutti i bug").
It exists because **a bug rarely carries an architectural decision**, and
because the PR is reviewed afterwards anyway: the control step is not lost by
approving the set, it moves to where it already was. So he reads the plans
once, says go once, and the PRs are built in parallel.

**Eligible** — every condition, checked on the analyst's verdict, not on the
title:

- `type` DEFECT;
- SINGLE-PHASE, size EASY or MEDIUM;
- **no open decision** in the verdict. This is the gate that makes the mode
  safe: the moment an analysis names alternatives, that issue is not a bug
  with an obvious fix, whatever its label says;
- the verdict names the files its minimal change touches (unknown files
  cannot be conflict-checked, and Step 3 needs them);
- unassigned, or assigned to him; no open PR on it.

Everything else stays in the normal lane, **said out loud, with the reason**,
one line each: `#1204 fuori dal via unico: WORKFLOW`, `#1188 fuori: decisione
aperta (due nomi possibili per l'hook)`. A set presented as "all the bugs"
that quietly dropped three is worse than no mode at all.

**How it runs.** Analyse the eligible set in background (this is him saying
*spend the reads*; `refs/batch.md`), hand it back as one digest — the eligible
set under *Pronte*, the rest under *A mano* or *Niente da fare* with the
reason — then ask **once**:

> Otto piani. Vai su tutte, o quali lascio fuori?

`vai` / `ok` / `procedi` / `si` approves the whole set. Naming numbers
excludes exactly those and approves the rest. Anything else is a conversation:
answer it, and re-ask the one question.

The clamp of `batch=N` does **not** apply here: the set is what it is, and
the answer is typed. What does apply is Step 3:
the conflict graph over the approved set, and the components run in parallel
while the members of one component run in sequence. Sixteen bugs are not
sixteen agents.

The merge stays out of it, as always: every PR opens with its reviewer
requested and the `needs-verification` label (worktree-traps.md), and nothing
is merged unattended. That is the later control step
this mode leans on — say so in the closing report rather than implying the
work is done.

## Step 3 — What can run in parallel, and what cannot

**Never hand the batch straight to N agents.** Build the conflict graph over
the approved set first, take its connected components, and run the components
in parallel while the members of one component run in sequence, in queue
order — the five ways two items conflict, and how to say the grouping before
launching, are in `<PLUGIN_ROOT>/skills/pr-loop/SKILL.md`, *What can
run in parallel, and what cannot*.

Four things are this loop's own:

- **the file list comes from the analyst, not from a diff.** There is no PR to
  read yet, so the intersection is over the files each verdict's minimal
  change names. An issue whose analysis names no files — a REQUEST with the
  design still open — is **not batchable**: it runs alone, after the parallel
  groups. Unknown means sequential.
- **another loop may be open.** Before each approved item starts, claim the
  files its verdict names, as the same file's *When another loop is open* says.
- **the same-issue edge starts earlier.** Two items meeting on one issue would
  also race on `gw issue edit --add-assignee`, before either has a branch.
- **`after` is an edge too.** An issue that follows another in the approved
  set joins its component and runs after it, whatever the files say. One
  that follows an issue outside the set — still open, not approved — is
  **not batchable now**: name it in the report with the number it waits
  for, and do not start it.

## Step 4 — Claim it, fix it, open the PR

Assign the issue if it has no assignee **before** starting
(`gw issue edit <n> --add-assignee @me`), comment "Working on this."
(`gw issue comment <n> --body "Working on this."`), and never touch an issue
somebody else holds. Base branch: the repo's default branch,
`gw repo default-branch`, never the one the harness reports.

Every fix agent runs one worktree of its own, under
`<PLUGIN_ROOT>/refs/worktree-traps.md` — the shared stash stack, the
`PYTHONPATH`, the per-agent scratch `GENRO_GNRFOLDER`, which test count is
worth believing, the push and PR rules to hand the agent verbatim. That file
is the protocol; hand the agent the analyst's verdict verbatim with it.

One accepted issue = one PR, in the issue's milestone when it has one
(worktree-traps.md, *Pushing and opening the PR*).

Then loop: back to Step 1 with the next batch, unless he has said stop.

### When one of them fails

Each agent returns `{n, status: ok|failed, pr, why}`. Then:

- the report is **per item, never aggregate**. There is no "batch completato"
  line: a group of four with one failure is three successes and one failure,
  said in four rows;
- a failure does not stop the others — but inside a **sequential** group it
  aborts the rest of that group, reported as
  *"#1128 non tentata: #1145 è fallita"*;
- an issue already claimed **stays assigned to him** — he did take it — and
  goes in the "still yours" list with the reason there is no PR.

## Step 5 — Report, whenever the loop ends

Reached by `basta` / `stop` / `per ora ok`, by an exhausted list, or by a
proposal he did not answer. Do not keep pushing the queue at him.

Tables: PRs opened (issue → PR → draft/ready → verified → assignee+reviewer+label)
— after a `bugfix` run, say in the same breath that the review of those PRs is
the control step that is still owed,
the failures with their reason, WORKFLOW ones with their phases, decisions
left to the user, finished work found on stale branches, and — the one that
makes stopping halfway clean — **what was never reached**, in queue order,
so picking it up later starts where this left off.

One comment per issue that genuinely needs its author (missing repro, request
already satisfied with the snippet, WORKFLOW phases) — never on an issue you
merely did not get to, and never where the ball is already the user's.

## The desk

Mark the rows you are on, so the dashboard is the radar instead of the feed,
and close the loop's request when it ends:

```bash
python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> --loop <loop-key> \
  --pr <n> --working "<one line: what you are doing on this one>"

python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> --loop <loop-key> \
  --batch 1145,1128,1059 --working "fix in parallelo, un worktree per issue"

python3 <PLUGIN_ROOT>/server/notify.py --repo <owner/repo> \
  --done <loop-key> "3 PR aperte (#1145 #1059 #1102), 1 fallita (#1128: la fixture pg non parte), 2 non raggiunte"
```

One feed line per action, in plain words, throughout. **The semantics of
those flags** — how the loop's key is built, why a batch marker is a set, why marking one member refines
it instead of collapsing it, why the loop closes ONE request however wide its
batches, and when `--failed` is the wrong word — are in
`<PLUGIN_ROOT>/skills/git-desk/SKILL.md` → *Rows and requests*,
*The loop's key*, *Say which rows you are on* and *Close the request when you are
done*. That file is the protocol;
this one only uses it.
