# git-workflow

A plugin for Claude Code and Codex for working a repository's pull requests
and issues as a queue: fourteen shared skills and a local dashboard server with no
dependencies outside the Python standard library.

The shape of the whole thing is one idea: **fetch paints facts; an explicit
triage publishes verdicts; the model judges only what fields cannot answer.**
The merge gate, the issue cross-check and the issue shortlist are computed
while fetching, on every read — a filter is not a verdict, and a model's copy
of one is a thing to keep in sync. The PR
triage grid and chase blocks are computed in Python and published by the
server itself, on the press — the model adds, per PR, only what a field
cannot say: the one line of what it is for, a conflict read off the diff, an
analysis.

Built for GitHub today, provider-abstracted so a migration to
[Forgejo](https://forgejo.org/) only means implementing one class against the
same normalized row shape (a first REST implementation ships in the box).

The dashboard's information design comes from Giovanni's *PR Review Desk*
prototype: the queue-with-states table, the summary strip, and the detail
panel are his; this repo replaces the mocked data with live provider reads and
wires the verdicts to the skills below.

Prefer pictures? There is an [illustrated quick guide](docs/comic/README.md) —
one page per skill — also bound as a [PDF](docs/comic/git-workflow-comic.pdf).

## Install

Claude Code:

```bash
claude plugin marketplace add fporcari/git-workflow
claude plugin install git-workflow@fporcari
```

Codex: point it at the marketplace in `.agents/plugins/marketplace.json` of
this repo; the skills are invoked as `$pr-triage`, `$issue-triage`,
`$git-desk`, and so on.

## Two hosts, one plugin

The plugin lives in `plugins/git-workflow/`, with a manifest per host
(`.claude-plugin/plugin.json` and `.codex-plugin/plugin.json`) and one
`agents/openai.yaml` per skill. The skills themselves are host-agnostic: they
say `<PLUGIN_ROOT>` instead of any host variable, and `refs/runtime.md` is the
one place that resolves it and answers the other host-specific questions —
how to ask the user a question, how to launch a detached desk, how to title a
session, how to delegate to a background subagent, how to spawn a dedicated one. The
four Claude Code wrappers in `commands/` are thin by design: they load a skill
and declare that host's tool names, nothing else. Explicit desk actions pick
their ephemeral backend with `--agent auto|claude|codex`. The launching
conversation stays attached by default — every click except triage is
executed there, as the command it stands for — and detaches only on request.
Read-only PR analysis can select a model and effort through the portable
`GIT_WORKFLOW_ANALYZE_*` variables, or their host-specific `CODEX` / `CLAUDE`
variants. `server/tests/test_packaging.py` pins the cross-host invariants.

## Quickstart

From the checkout of the repo you want to work. Pick the line that matches
what you actually want.

**"What is on my plate?"** — read-only, no side effects, a few seconds:

```
/pr-triage
```

Every open PR you are involved in, split into five blocks by the kind of work
each needs, plus copy-pasteable messages for the people you are waiting on.
Then it offers to act on it.

**"Just deal with it."** — the loop, one PR at a time:

```
/pr-loop
```

First the moves that need no permission (merging your own fully-approved PRs,
answering a review request that named its own fix, realigning your `DIRTY`
branches), then everything else presented four lines at a time for a
go-ahead. `basta` ends it, and what was not reached is listed in queue order.

**"These three, and I have already decided."**

```
/pr-loop 1145,1128,1059 batch=3
```

Exactly those, in that order, then stop. They are analysed by background
agents, at most four at a time, while you do something else; you are
interrupted twice — once with a digest of the proposals (ready, yours by hand,
nothing to do), answered in one go, and once with the outcome, each fix in its
own worktree. `refs/batch.md` is the protocol.

**The same three lines on the issue side**: `/issue-triage`, `/issue-loop`,
`/issue-loop 1156,1149 batch=2`.

**A PR an agent opened is a subordinate's PR.** `issue-loop` and `issue-work`
label every PR they open `needs-verification`: it stands under your login, but
the hands were not yours, so the desk reads it as work to check, not as your
own — `verify it` comes before any merge, in a repository where there is
nobody else to ask. Where somebody else IS asked, that review is the
verification and the regime does not fire at all. `pr-analyze` answers with a
numbered verification plan, `pr-loop` shows the plan as the checklist you
approve, asks which instance to run the browser checks on, and hands it to a
fresh agent that serves the PR from its own worktree — never your running
instance. The pass closes by removing the label and recording the tested SHA
on the desk, not by publishing a review you would have signed yourself; a
push past that SHA asks for the run again, and the merge is then your
decision. The
launch recipe is the repo's own (a `run`/`ui-test` project skill or
`.claude/launch.json`); without one the UI steps come back blocked, not faked.

**"Show me, don't tell me."** — the detached dashboard:

```
/git-desk
```

One local page over three sections — **Pull request**, **Issue**, **A chi
tocca** (per person, whose move it is) — in the Browser pane beside the chat
on Claude Code, or in the browser on Codex. It opens at once on facts and
only triages in background: the reviews asked of you wait under *Da
rivedere* with ▶ pr-loop on the row, and the loop reads them. Once read —
by a loop, or overnight by `/pr-nightwork` — they are sorted: approve the PRs the analysis would sign (one key on the row,
or several picked at once), send the changes it would ask for (the motivation
editable in the open row), and decide the doubtful ones, with the doubt and
the leaning in front of you. The merge stays with the author. The launching chat
is titled `Git desk · owner/repo · 2026-09-09 14:32` when the desk opens and
gets a ` · closed` suffix once the desk is gone — the server registers itself
at boot, and the chat's listener ends by itself when the desk has stopped —
so the session list tells the two apart.

Attached clicks carry the originating desk, owning session and a unique
request ID. A second chat cannot silently take over a live desk. Each chat
executes one click at a time, and late results cannot overwrite a newer
request. After updating, restart existing desks and chat
listeners to use the new routing protocol.

## What is in the box

### Read the queue — no side effects

| skill | what it does |
|---|---|
| **`pr-triage`** | Every open PR you are involved in, split into five blocks by the kind of work each needs: mergeable now, trivial action, reviews you owe, people to chase (grouped per person, ready to paste), and the calls only you can make. Each row carries number, date, author, what it is, what is to be done, and whether `pr-loop` would handle it unattended — read from the provider's fields, never by reading diffs. Hands over to `pr-loop`. |
| **`issue-triage`** | The ten most recent open issues nobody has looked at yet, each with an urgency band and its one-line reason, the issues it is better worked after, and a proposed resolution order that honours those dependencies; classified DEFECT / REQUEST / QUESTION / DOCS, with existing branches and PRs cross-checked. Its most valuable find is finished work sitting on a branch with no PR. The filter and the cross-check are the desk's; what it writes back is per issue — the position in the order, the urgency and why, the `after` list, the verified type, the finding, and the date that lets the desk tell a fresh reading from an overtaken one. `issue-loop` takes that order as its queue and treats `after` as an edge. Takes `batch=N` and `mine`. |

### Make the queue true — before planning on it

| skill | what it does |
|---|---|
| **`git-cleanup`** | Explicit only. Finds what is already resolved and which labels no longer say the truth, over every open issue and PR (or the numbers named, or one side with `issue` / `pr`). The facts are computed, not read by a model: an issue a merged PR closes on the default branch, a PR whose merge would change nothing on its base (the squash case), a PR whose issues are all closed, two labels of one scoped group, a title naming a type no label carries. The model reads each candidate before proposing it — an issue reopened on purpose stays open — and checks the labels against the repository's own rules. One numbered table with the evidence per row, one answer (`1,3 vai; 2 no`), then only the approved rows are written and read back. `deep` also runs `issue-analyze` on the issues no PR touches. Never merges, never closes somebody else's PR on its own, never closes an issue that waits for a release. |

### Work the queue — the loops

Both are **explicit-invocation only**, and both take the same mandate:
`1145,1128` names the working set (exactly those, in that order, then stop),
`batch=N` (N > 1) runs the analyses in background and hands them back as one
digest, clamped to 20, with at most four agents running at once. Launched
from the desk chat, each loop runs in a child session of its own, so several
loops run side by side, two of the same kind included: a row already in an
open loop waits for it, the others can go to a new one.

| skill | what it does |
|---|---|
| **`pr-loop`** | Drives the queue until nothing is left that only you can do. Lane A acts without asking — merges your fully-approved PRs, answers small *named* review requests, realigns `DIRTY` branches by merging the base in — and iterates until a full pass changes nothing, because its own merges change the queue. Lane B is everything else, presented as author / problem / history / proposal followed by an explicit confirmation question. Canonical home of the rule for what may run in parallel. |
| **`issue-loop`** | The same loop over the open issues: take the most urgent, analyze that one in a fresh context, propose it in four lines, and on a go-ahead assign it, fix it in a worktree and open the PR. `bugfix` is the wide mode: every eligible bug analyzed, all the plans read at once, one single go-ahead, then all the approved PRs in parallel — a bug rarely carries an architectural decision, and the PR review is still the control step. A WORKFLOW or HARD issue, or one whose fix needs hands on the UI or on tests, is read in a sub-chat of its own, which waits for your go. |

With `batch=N` an approved batch is never handed straight to N agents: the
loop builds a conflict graph first — same file, stacked PRs, the same issue, a
merge or a realign sharing a base — and runs the connected components in
parallel while the members of one component run in sequence. Unknown means
sequential. Across loops the same rule holds through claims
(`server/claims.py`): an item whose files another open loop holds waits, and
merges on one base take turns. Failures are reported per item; nothing ever says a group
succeeded.

### Analyze exactly one

| skill | what it does |
|---|---|
| **`pr-analyze`** | One PR, read properly: a compact fresh probe first, reusing the desk's normalized row and any still-valid problem statement. When only the head changed after a review, it compares the reviewed SHA with the new head and stops before the full diff if PR-owned behaviour is unchanged. Otherwise it gathers the complete snapshot and diff once. Exact local Git objects accelerate reads without trusting the working tree. Returns author / problem / history / one proposal and the verdict the desk sorts by — approve, changes with the review body, doubt with its hunk; on your own PR fix or decide with three options — asks for confirmation, and prepares any draft worth posting, never signed by the tool that wrote it. Read-only — never posts, never pushes. Run headless by the desk's preparation and by the nightwork. |
| **`issue-analyze`** | One issue, in a virgin context: verify the root cause in the actual code (DEFECT), walk the reuse ladder (REQUEST), find the proving line (QUESTION/DOCS). Returns a typed verdict with the minimal change and a verification plan. Read-only — never branches, never comments. |
| **`issue-work`** | The mandate of a session spawned for a single issue: analyze it fresh, then either fix it in a worktree and open the PR when it is one coherent change, or lay out the phases it really needs. |

### Ship a release

**Explicit-invocation only**: they push, merge and deploy. The cycle they
close: `git-cleanup`, the Regia of `project-desk` where the next release's
issues are chosen into a milestone, `release-cluster` on the milestone,
`release`, the testers' page, the bugs that come back from it worked from
the desk, and again from the choice.

| skill | what it does |
|---|---|
| **`release-cluster`** | The next release's milestone, or a tester's batch after a demo (`127,129 pr=136`, which enter the milestone), shipped to the trial instance within a day, in one or two release groups. The items are analysed in parallel into a table ordered on code files only; the shipping path (deploy trigger, branch protection, database upgrades, seeds, help docs, tester page) is asked up front and may be kept in the repository's CLAUDE.md under `## Shipping`; one session per item works from the default branch and never pushes; the coordinator checks each lane, then pushes it and opens its PR in the milestone, so an open PR there is a checked one; `release` lands them, and the coordinator follows the deploy, refreshes a dedicated database, dry-runs the docs sync, and finds a code marker on the live site before the tester page says *Da provare*. The cluster lives in a ledger (`gw release show`), so a compacted chat or another session goes on from there, and each PR is checked against the rest of the release the moment it opens. A page keeper, a session of its own, watches the tester's page, answers the tester, turns observations into notes or issues, and writes item status only on the coordinator's word. |
| **`release`** | Lands a release on the default branch. What goes in is the user's word: the open PRs of the release's milestone, plus any PR labelled `release`. They are merged into a fresh `release_<ddmmyyHHMM>` branch (generated files rebuilt, prose conflicts shown before they are resolved), the tests run, one PR goes to the default branch and lands with a merge commit on a go-ahead. The milestone is then closed under the release's name, with what did not ship carried to a new one of the old title, and the testing round is opened on the testers' page: one entry per issue shipped, *In rilascio* until the site check, which the skill makes itself. `gw release plan` computes what goes in, what stays out and which PRs will conflict; `gw release status` catches a commit pushed after the build, so no PR is closed as shipped with work left behind. A PR still marked `needs-verification` ships, and its check is an entry for the tester. A broken site has a written way back. |

### Prepare overnight — read-only

Both are **explicit-invocation only**: launched by hand in the evening, they
run the preparation the desk runs when it opens (`server/preparation.py`) and
nothing else, with the read-only `ANALYZE` profile. Every result is keyed to
the PR or issue as it was read, so whatever moves before morning shows as
stale and is the only thing prepared again at open; the two triggers share
one lock per kind and repository, so an evening run still going is shown by
the desk, not doubled. Nothing is posted, pushed or assigned.

| skill | what it does |
|---|---|
| **`pr-nightwork`** | One `pr-analyze` job per PR that asks for your judgment and whose analysis is missing or stale, four at a time, plus the conflict readings owed on your own `DIRTY` PRs. A failure costs only its PR. The outcome lands in the desk's feed and under `runs.pr-nightwork`. |
| **`issue-nightwork`** | Ranks the shortlist — the open issues nobody holds, cited by no open PR, that you never commented — then runs one `issue-analyze` job per shortlisted issue without a current analysis. The outcome lands in the desk's feed and under `runs.issue-nightwork`. |

### The dashboards

| skill | what it does |
|---|---|
| **`git-desk`** | The detached desk server (default port 8399, a free one when that is taken) and its page. *Pull request*: Da vedere (every PR whose next move is yours: pick and ▶ pr-loop), In attesa, Tutte, Chase — your own PRs are merged, fixed or answered, never approved. *Issue*: Da chiudere (already fixed by a merged PR: a PR merged on the default branch that closes it, or the analysis' `fixed_by`), Per Claude (easy, single-phase, nobody's), Da prendere, Shortlist and the rest; an issue an open PR closes sits in Con PR, one a merged PR closes on a base that is not the default branch in In collaudo, out of both lists above. *A chi tocca*: per person, the PRs and issues whose next move is theirs (an issue a PR carries shows only as that PR's "chiude #n" line), with the chase to paste, and last the issues in collaudo, nobody's until the release. It only triages at boot, and says so in small at the bottom; the launching chat stays attached by default and executes every click — reviews and closings only there, with the command echoed. The skill also defines the JSON/job contract. |

### The project desk

Claude Code only: both pages are Claude artifacts.

| skill | what it does |
|---|---|
| **`project-desk`** | Two linked pages per repository, from templates shared by every project. The *Regia*, for whoever directs it: what is open and who must move, the questions waiting on the client, the issues picked for the next release (aligned to the forge's open milestone) and the release train, the testing round, the delivery history, shared documents, and a chat that drafts issues to confirm. The *Collaudo* page, for the testers: the entries to try at each round with their ticks, and a form for observations and messages. `collaudo` creates the testers' page or opens a round from the entries marked ready in the Regia; `rientro` copies the testers' answers back. A project is one `regia.json` (labels, how it ships, client, bucket) and an optional `project.py` for its own sources, kept outside the repository. |

`plugins/git-workflow/server/` is the code under it: a zero-dependency
Python stdlib server that reads the provider, prepares the analyses the desk
owes, computes where every row stands (`stances.py`) and serves one page.

### The mod — what the chat shows, Claude Code only

The plugin carries a Claude Code mod (function hooks, `hooks/register.tsx`)
for the chat a desk is attached to. It draws no desk of its own: the desk is
the page, in the Browser pane.

- **one row per desk request of this chat**, tagged `PR` (magenta) or
  `ISSUE` (green), always with its repository: in coda, in chat ora, in
  background, **aspetta te** first and in yellow. ↗ opens the loop's chat
  in the desktop app (elsewhere a toast gives `claude --resume`), ✕ closes
  the row for good, across restarts; a closed desk takes its rows with it;
- **a status line** `PR ⏳1 ⏸1`: the loops at work and the ones waiting;
- **a toast** when a loop starts waiting for you or closes;
- **a guard on a bare `vai`**: with two loops waiting for an answer it does
  not enter and asks which one; with one, the chat is told which it answers;
- **`/desk`** opens this chat's desk in the Browser pane, or launches one;
  the `git-desk` skill calls the mod's `desk_open` tool to learn the session
  id and whether to open the page now.

It reads the desk state files under `~/.local/state/git-workflow/` every four
seconds, re-reading only a file that changed, and asks the desk's own server
whether it answers, marked as a background poll; no model. `claude plugin
test plugins/git-workflow` runs its tests.

## The dashboard

The skills launch it; you can also run it by hand:

```bash
python3 plugins/git-workflow/server/prdesk.py        # repo from the cwd's origin
python3 plugins/git-workflow/server/prdesk.py --repo owner/repo --desk issue
python3 plugins/git-workflow/server/prdesk.py --org erpy   # every repo of an owner
cd ~/Development/erpy-org && python3 …/prdesk.py           # a folder of clones
```

**One header row, a toolbar, the rows.** The header holds the scope, the
three sections as a segmented control with their counts, the preparation
while it reads, the chat state and *Chiudi il desk* in red, in view. Under it
a toolbar of its own colour holds the section's filters — a filter is a tab,
a key is a button, and they never look alike — and the page opens on the
first filter with something to do. Rows are two lines, striped and ruled,
each with its link out to GitHub. A click opens the row in place: what it is
for, what Claude read, the doubt and the leaning, the motivation to edit,
the facts and the gate of its base, and its keys; a second click, or Esc,
folds it. `j`/`k` move, ⏎ opens, `x` picks, `o` opens GitHub, `a`/`r`
approve or ask changes on an open review. No preview pane and no Analizza:
the preparation reads the PRs. Jobs, reports and the feed live in a drawer at
the bottom, its last line always in view. A failed preparation is a banner
with its reason and *Riprova*. Colours follow the system's light or dark
theme, with a key to choose one; a narrow window puts the keys under the
filters.

**A scope of several repositories.** `--org [host/]owner` covers every
repository of that owner with an open issue or PR (one cross-repo search: no
`read:organization` scope needed on Forgejo); a cwd that holds clones without
being one covers that folder, other owners included; `--folder DIR` and
repeated `--repo` add up. Each member keeps its own cache, state file, jobs
and click ledger — exactly the files a desk of its own would write — and the
page merges them: every row is `repo #n`, every click names its repository,
a run across repositories becomes one loop per repository, each in its own
clone. Clones are found, not configured (the cwd, its children, its parent's
children, `--clones DIR`); a member without one is read and analyzed but never
worked, and the page says so on its rows. The scope button lists the members
and their clones, and hides a member from the page without changing the scope.

Open the URL of the `desk on http://127.0.0.1:<port>` line it prints: 8399
for PRs and 8398 for issues when free, a free port the OS picks when another
repo or the sibling desk holds it, and the running server's URL when the same
desk of the same repo is already up (then the new process just exits). An
explicit `--port` is strict. A desk nobody has used for two hours, with no
job running, exits on its own (`--idle-exit`); the page polling while
hidden, or the mod polling, does not count as a use.

Options: `--repo` (repeatable), `--org`, `--folder`, `--clones`,
`--provider github|forgejo|fixture`, `--me`, `--port`,
`--idle-exit`, `--refresh-after`, `--agent auto|claude|codex`, `--keep-state`,
`--keep-cache`, `--no-prefetch`, `--no-prepare`.

**It prepares at startup, and never blocks on it.** It fetches the provider
itself and paints in seconds; then, in a thread of its own, it runs the
preparation — the grid, one `pr-analyze` job per PR whose analysis is missing
or stale, smallest first, the conflict readings owed on your `DIRTY` PRs,
and beside them the issue ranking and the shortlist's analyses, four jobs at
a time with one kept for the issues. A PR over 1500 lines of code (tests,
generated bundles, docs and lock files are not counted) is read folder by
folder up to 5000 lines, with twice the time, and stays among the doubts with
Claude's leaning whatever it concludes. While the desk is looked at, a
provider read older than 30 minutes is repeated and what moved is prepared
again. A PR that did not move
since the last preparation keeps its verdict and costs nothing; each row
moves into its filter as its job lands, and you work on the ready ones
meanwhile. `model_tasks` names only the stale analysis or conflict
artifacts. A re-read prepares again what moved; `--no-prepare` leaves it to
`POST /api/prepare`. Completing a loop, an order or a review asks every open
tab for one fresh provider snapshot.

**Public clicks are exact.** *Approva*, *Chiedi modifiche* and *Chiudi*,
on a row or on the picked rows, carry the rows shown, on the head shown, with the text shown, to the
attached chat, which runs them with the command echoed (`▶ approva #1164
#1163`); a PR that moved since you saw it is refused, your own PR is never
approvable, and without an attached chat the key does not leave. Any other
picked rows go to `pr-loop`/`issue-loop` as one batch, exactly those, in that
order. The same mandate is typed directly at the skill:
`/pr-loop 1145,1128 batch=2`.

Acting belongs to the skills, which log every action on the PR itself.

## Verdicts

`plugins/git-workflow/server/verdicts.py` ports section 7 of the pr-triage skill
— the closed verdict vocabulary (`merge it`, `answer the review`, `realign
with the base`, `waiting on <login>`, …). Explicit triage publishes its grid;
after that the same engine re-verdicts it on every provider read. It is restricted to what the fields can
honestly answer: anything that would need a diff read is reported as `asks`
and left to `pr-loop`. The single fact a model hands back to it is
`conflict_kind` — mechanical or substantive, keyed to the exact head/base pair — which is what turns a `DIRTY`
row of your own into an unattended realign. The `autorun` column mirrors what `pr-loop` does unattended (A1
merge, A3 realign) versus what it brings to you for a go-ahead.

## Providers

The server, the verdict engine and the UI speak one normalized row shape
(documented in `plugins/git-workflow/server/providers/base.py`). Providers
translate a hosting
service into it:

- **github** — shells out to the authenticated `gh` CLI, reusing the
  exact GraphQL documents in `plugins/git-workflow/server/gql/`.
- **forgejo** — REST against the Forgejo/Gitea API v1. Credentials like
  `gh auth login`, once for every host and harness: a macOS keychain item
  `security add-generic-password -s FORGEJO_TOKEN -a <host> -w` (account =
  the instance's host, password = a token with repository and issue
  read/write, user read); `FORGEJO_URL` and `FORGEJO_TOKEN` in the
  environment override it and are the way on other platforms. Known gap: the
  API does not expose review-thread resolution, so `unresolved` is always 0.
- **fixture** — a recorded payload replayed with no network. What the test
  suite runs on.

The provider is read from the checkout's `origin`: github.com is GitHub, the
host of `FORGEJO_URL` is Forgejo, anything else exits 2 — never a default,
because a GitHub read against a Forgejo checkout returns an empty queue, and
an empty queue reads as "nothing to do". A new service is one class with a
`hosts()` list and one entry in `PROVIDERS` (`server/providers/detect.py`).

## gw — one CLI over every provider

`plugins/git-workflow/bin/gw` (link it into PATH) is what the skills call
instead of `gh`, so a skill written once runs on GitHub and Forgejo:

```
gw whoami · repo info · repo default-branch · collaborators
gw repo gate [BRANCH]... · repo compare BASE HEAD · repo file PATH --ref SHA
gw pr queue · pr list [--state] [--mine] · pr list --reviewed-by L · pr view <n> · pr reviews <n>
gw pr probe <n> · pr snapshot <n> · pr threads <n> · pr requests <n> · pr files <n> · pr diff <n> [--name-only]
gw issue list [--unseen] · issue view <n> · label list
gw milestone list [--state] · milestone view TITLE · milestone ensure TITLE [--description D]
gw milestone close TITLE [--rename NEW [--carry]]
gw cleanup [--issues | --pulls] [N]...             # git-cleanup's facts: resolved, empty, superseded, label hints
gw issue create --title T --body-file F [--label L] [--assignee @me]
gw pr create --title T --body-file F --head BRANCH [--base B] [--draft] [--label L] [--assignee @me] [--reviewer L]
             [--milestone TITLE | --hold WHY]
gw pr edit <n> --add-reviewer L | --remove-reviewer L · pr comment <n> --body-file F [--edit-last]
gw pr reply <n> COMMENT-ID --body-file F · issue edit · issue comment
gw issue edit|pr edit <n> [--add-label L] [--remove-label L] [--milestone TITLE]
gw pr merge <n> [--squash] [--delete-branch] · pr verified <n> --sha SHA
gw pr review <n> --approve|--request-changes --commit SHA [--body-file F]
gw issue close <n> --body-file F · pr close <n> --body-file F [--theirs]
gw label ensure NAME [--color HEX] [--description D]
gw api <endpoint> [-X METHOD] [-f k=v] [-F k=json]   # {repo} expands to owner/repo
```

JSON out, the same shape on both services (`server/providers/base.py`). Exit
1 when the service refuses or the item does not exist, 2 when the origin's
host is unknown. `pr create` refuses a reviewer who is not a collaborator and
exits 1 when the body's `Fixes #n` linked nothing. `pr merge` reads the PR
back and reports the state of every issue its body closes. `-f` sends a
string, `-F` a JSON value — a form field typed as a bool refuses the string.
`pr review` reviews the head you read or nothing (a moved head, your own PR,
an empty motivation are refused), and `pr review` and `issue close` refuse a
text that credits a tool. `pr close` closes unmerged with the comment that
says why, and refuses somebody else's PR without `--theirs`. A milestone is
named by its title; `milestone close` refuses while it holds open items,
unless `--rename NEW --carry` moves them to a new milestone with the old
title. There is no verb that rewrites a PR body.

## Tests

```bash
plugins/git-workflow/server/tests/run.sh
```

No network, no GitHub, no rate limit: a few seconds on the fixture provider.
The Python suite covers the row contract, verdict engine, merge gate,
five-block partition, issue cross-check, cache and cross-host packaging
invariants (`test_packaging.py`). The UI checks drive the **real**
`static/index.html` against a **real** desk process through a small DOM shim,
so it is the page's own render path that runs, on a desk the real
preparation filled with a fake `claude` (`tests/fixtures/fake_claude.py`).
`plugins/git-workflow/server/tests/README.md` says what each file is for.
The mod's tests run with `claude plugin test plugins/git-workflow`, on the
terminal and desktop surfaces.

## Your own PRs ship by default — 0.81.0

A PR entered the next release only when it closed an issue of the milestone or
somebody labelled it. The others stayed out, and the plan did not name them:
that is how a PR grows old while newer decisions contradict it. Now, where the
default branch's CLAUDE.md says `release-train: yes`, `gw pr create` puts the
PR in the open milestone, or under the `release` label when none is open. It
does so only for an author who may merge into the default branch: a
collaborator who may not still waits for the user's word. On a default branch
with no protection, everybody with write access may.

`--hold "<why>"` keeps a PR out and writes the reason on it. `gw release plan`
lists in `left_out` the user's open PRs that would stay behind, and `release`
and `release-cluster` ask for the fate of each: in, closed, or out with the
reason.

## The analyses never call gh — 0.80.1

0.80.0 took `gh` out of the skills' commands but told no agent to leave it
alone: an analysis whose brief named both used `gh api`, and waited half an
hour on a permission prompt. The analysis skills and the brief of every
background agent now say it: the service is read through `gw` only.

## Every read through gw — 0.80.0

The skills still read GitHub through `gh`, so on a Forgejo checkout an
analysis or a triage had nothing to read. Each of those reads is now a `gw`
verb, and a test keeps `gh` out of the skills. A read-only job is granted the
read verbs by name: `gh api graphql`, which it was granted before, can also
write. `--repo` goes before or after the verb: the merge command the desk
hands over puts it after, and was refused.

What Forgejo does not serve is said, never returned empty: no probe, no
compare with patches, no list of the PRs somebody reviewed, no reply inside a
thread.

## A release that remembers — 0.79.0

`gw release` is the release as a computation and a file. `plan` reads the
milestone and the label, says what is in, out or his to decide, and merges the
heads in memory in the order of the build: a conflict is known by file, kind
and the other PR when the PR opens, not on the shipping day. `status` compares
what was built with what the PRs hold now. A PR that received a commit after
the build used to stay open after the merge and be closed by hand as shipped:
now it stays open, with the missing commits named. `set`, `show` and `done`
keep the ledger, so `release` and `release-cluster` pick up where a chat
stopped. `gw checks` reads the checks of a PR or a commit on both services.

`needs-verification` no longer weighs on a release: the PR ships and the
tester gets an entry that says what to verify.

`refs/shipping.md` is what follows the merge, for both skills: the deploy, the
marker on the live site, the testers' entries turned to *Da provare*, and what
to do when the site is broken, with what a revert does not undo. `release`
alone used to stop at the merge. It now also builds in
`.claude/worktrees/`, realigns the branch a repository says follows the
default one, and refreshes the Regia. An issue of a milestone takes the PR
`issue-loop` opens into it.

## Two loops of the same kind — 0.78.0

0.72 gave every loop a chat of its own, but the desk's ledger still had one
key per kind: with an `issue-loop` running, a second one from a row was
answered "in coda" and dropped, its rows took the highlight from the first,
and a loop closing by hand closed the other's request. Now a loop's key is its
numbers (`run:issue-loop:1128-1145`), so each has its own request, highlight,
claims and report. What locks is the row, not the button: a row in an open
loop cannot be launched twice, every other row can. The loop over the whole
queue stays one per kind and leaves the others' rows alone. Before an approved
item starts, its loop claims the files it will touch (`server/claims.py`):
the check and the write are one locked update, and a claim falls with its
loop's request or after two hours without renewal.

## A Regia per project — 0.77.0

How a release is chosen is now a setting of the project, not of the page.
`release.pick: "with_pr"` in `regia.json` is for a project that releases what
is already built and tried: the Release tab lists only the issues that have a
pull request (open, merged, or carrying the `staged` label) and says for each
whether one is open on the release base, and the choice of what to work on
moves to the Issue tab, a tick per issue and the work command for the ticked
ones, kept in the reader's browser. Without the key the page is unchanged:
every open issue in the Release tab, the work command next to the milestone.

## The milestone is the release — 0.76.0

The next release is now the forge's open milestone, from the choice to the
testers. `release-cluster` with no numbers works the milestone's issues, and
its coordinator no longer merges lanes into a local release branch: it
checks each lane, pushes it and opens its PR in the milestone. `release`
lands the milestone's open PRs together with any PR labelled `release`
(still the way in for a PR outside the milestone, and the only rule where no
milestone is open), says which issues of the milestone no PR covers, and
after the merge closes the milestone under the release's name, carrying
what did not ship into a new one with the old title. Then it opens the
testing round on the testers' page of `project-desk`: one entry per issue
shipped, *In rilascio* until the site check. `gw` learns the milestones on
both services (`milestone list`, `view`, `ensure`, `close`, and `--milestone`
on `issue edit`, `pr edit` and `pr create`). The Regia counts a PR of the
milestone as on the train and hands over `release-cluster` for the chosen
issues; the page itself still runs `tea`, never `gw`, so a reader needs no
plugin.

Not covered: a repository whose work lands on a branch other than the
default one (`develop`, released by a PR to `master`). `release` still takes
only PRs based on the default branch.

## A queue that says the truth — 0.75.0

`git-cleanup` is the fourteenth skill, the step before choosing what goes in
a release: it finds the issues and pull requests that are already resolved
and the labels that no longer hold, and writes only what one answer
approves. `gw cleanup` computes the facts (`server/cleanup.py`): a merged PR
that closes an open issue, on the default branch or already released; a PR
whose merge would leave its base as it is, read with `git merge-tree` so a
squash does not hide it; a PR whose issues are all closed, with the PRs that
closed them. `gw` learns to take a label off (`--remove-label`), to list
the labels with their descriptions and to close a pull request with its
reason. On Forgejo a label of the organization is now found when adding and
removing, where the token can read it.

## A desk for the project — 0.74.0

`project-desk` is the thirteenth skill: a project page and a testers' page
per repository, published as Claude artifacts from two templates the skill
carries. A script reads the forge through `gw` into the snapshot the first
page shows; a second one opens either page offline in headless Chrome and
reports what every tab renders, so a configuration mistake shows before the
publish. How a project ships is configuration, not code: the `release`
skill's branches by default, or every merge on the default branch for a
repository that works on `develop`. The tester page of `release-cluster` is
made here when the trial has none; the keeper and the status flips stay
where they were.

## A merged PR is not an open one — 0.73.2

GitHub lists the merged PRs that close an issue together with the open ones,
and the desk counted them all as open: an issue whose fix was merged on the
default branch but stayed open (genropy #1832, fixed by #1836) sat in *Con PR*
and in *A chi tocca* as work in progress. Only open PRs count now, and an
issue a PR merged on the default branch closes goes to *Da chiudere* with
that PR as `fixed_by`, without waiting for an analysis. In *A chi tocca* a
thread with a PR shows the PR, and the issue only as its "chiude #n" line:
an issue somebody is already working on is not one more thing to look at.

## A chi tocca knows what waits for the release — 0.73.1

An issue in collaudo is assigned to whoever fixed it, so *A chi tocca* still
put it under *Tocca a te* with "iniziala". It now sits in a group of its own,
*In collaudo*, last, its move the PR that fixed it and the base it was merged
on: nobody's move until the release closes it.

## In collaudo — 0.73.0

teamset merges its PRs on `develop`, reopens the issue and closes it only
when the change reaches `master`, the default branch: the desk listed those
issues as free. It now also reads every open PR of the repository and the
100 most recently updated merged ones, once per cache round in the
cross-check, and takes their `Fixes/Closes/Resolves #n`. An issue an open PR
closes goes to *Con PR* even when the PR does not involve you (teamset #116,
whose PR is by a deleted user); one closed by a merged PR whose base is not
the default branch goes to the new *In collaudo* view, out of Da prendere,
Shortlist, Unassigned, Per Claude and Da chiudere. Where the clone has the
merge commit and it is already on `origin/<default>`, the change is released
and the issue comes back.

## ↗ leads to the loop's own chat — 0.72.1

A loop run by a child session still pointed the desk row's ↗ at the desk
chat, which took the click, and in the desk chat itself the row had no ↗ at
all. The child now parks the click again on its first move with
`chatdesk.py park --runner <its session id>`; the request stays the desk
chat's to close, and the row's ↗ opens the child, from the desk chat too. The
child shows its own loop's row, without a ↗ to itself.

## Every loop in a chat of its own — 0.72.0

A loop launched from the desk ran in the desk chat, so a second loop queued
behind the first. Now every `pr-loop` and `issue-loop` started there — a ▶
click or the command typed in that chat — runs in a child session: a pr-loop
on three PRs, an issue-loop on two issues and another pr-loop on two PRs go
side by side, each with its own questions and digest. The desk chat parks the
click and takes the next one at once; the child closes it under the desk
chat's session id. A click is an automated turn, where the desktop app
refuses to start a session, so from a click the child comes as a card started
with one click; a typed command starts it at once. Inside an issue-loop, an
issue whose fix touches the UI or needs tests written or a browser pass gets
a sub-chat of its own, like a WORKFLOW or HARD one. `refs/runtime.md` gains
*Loop sessions*.

## A release needs no switch — 0.71.1

`/release` no longer looks for `release-train: yes` in the repository's
CLAUDE.md: invoking it is the user's statement that he handles the merges
there. It reads the default branch's protection before building, and a rule
that asks for an approval, or a merge whitelist without him, is named at once
with the setting to change, instead of surfacing as a refused merge at the
end. `pr-loop` and `/release-cluster` keep the line for what the `release`
label means.

## A tester's cluster ships in a day — 0.71.0

On 2026-11-12 a coordinator chat shipped a tester's post-demo issues on
softwell/demetra in about three hours, and the phased workflow did not fit:
the items were small and independent, and the time went to integration,
deploy, data and verification. `/release-cluster` is that run as a skill.
The shipping path is asked before any lane starts; lanes are sessions cut
from a local release branch that never push; the tester's own PRs are
cherry-picked with their author and fixed on top instead of reviewed; shared
documents never serialize the order; the database is refreshed on a dedicated
one; the docs sync is dry-run first; and nothing reads as live until a marker
of the new commit is found on the site. `refs/runtime.md` gains *Lane
sessions*, for the host limits on starting the next lane, and *Tester page*,
with the page keeper: the tester's comments reach a session of its own, not
the release chat.

## A heavy issue gets a chat of its own — 0.70.0

An issue-loop batch on genropy read a multi-tenant audit in a background
subagent: it came back WORKFLOW, HARD, with a design decision open, and all
the user had was a report and a line suggesting `issue-work`. Now an issue
whose reading is WORKFLOW or HARD — known from an earlier record, or from the
subagent's verdict — is started in a sub-chat of its own, visible and
steerable, with the verdict in its brief. The sub-chat runs `issue-work` in
sub-chat mode: it shows the analysis and waits for a go before claiming,
branching or commenting. The digest lists it under **In sottochat** with its
link and does not wait for it; EASY and MEDIUM issues stay in the digest, open
decision or not. A desk click is an automated turn, where the desktop app
refuses to start a session: there the sub-chat comes as a card started with
one click.

## The release train, as the first real release ran it — 0.69.0

The first release on softwell/demetra found four gaps. A conflict no longer
leaves a PR out by itself: files the repository's CLAUDE.md declares with
`release-generated: <glob>... <- <command>` take either side and are rebuilt
once after the last merge, prose conflicts are resolved on the user's
go-ahead, and only the rest leaves the PR out. The repository's tests run on
the release worktree before the push. A merge the branch protection refuses is
handed to the user with the setting to change, never forced. And on a
release-train repository the `release` label clears `needs-verification`: the
user's label is the verification.

## The release train — 0.68.0

A repository whose CLAUDE.md carries the line `release-train: yes` has one
judge and a default branch that moves once per release. Pull requests are only
for working in parallel; the `release` label is the approval, on the user's own
PRs too. `/release` merges every open PR labelled `release` into a fresh
`release_<ddmmyyHHMM>` branch cut from the default branch, leaves out the ones
that conflict, opens one PR that closes every issue they close and, on the
user's go-ahead, lands it with a merge commit, never a squash, so the included
PRs read as merged. There `pr-loop` never merges by itself, approves with the
label, and on a collaborator's PR may propose *correggo io e approvo* instead
of a change request: the fix pushed to the PR branch, a comment saying what
changed and why, the approval and the label.

## Fable only for a second opinion — 0.67.1

The model policy no longer sends the launching chat and the `OPERATION` jobs to
Fable. Fable has a weekly limit of its own, and a loop that spawned its
operation jobs there spent it without anyone choosing Fable. The chat now opens
on `opus` at effort `high`, `OPERATION` keeps its `opus` default, and Fable is
kept for a second opinion the user asks for, as one explicitly named subagent.

## A loop's row takes you to its chat, and ✕ closes it — 0.67.0

A loop's row now has ↗, which opens the chat the loop runs in, found among
the desktop app's sessions by the CLI session id the desk's ledger keeps;
outside the app a toast gives `claude --resume <id>`. ✕ closes a row for
good: it used to come back as soon as the loop changed status or report, and
on every restart, since it lived only in the session; now it is kept in the
plugin's store, by request id, so the loop's next run still shows. The rows
of a desk that was closed, or of a desk before the running one, are gone
with it, instead of waiting out the day a request asking for you can last.

## No desk notice — 0.66.0

The mod's notice above the prompt (`● DESK genropy · 2 da rivedere —
dgpaci #1616`, *Apri il desk*, and its toast) is gone: now that the desk opens
at once it only told you to open what was already open. The loops' rows, the
status line and the toast when a loop starts waiting for you or closes stay.
`/desk` answers with the link where the host has no Browser pane, and with no
desk asks the chat to launch one, instead of submitting a prompt from inside
the command, which the host refuses.

## Da vedere, and the desk fits the side pane — 0.65.0

The triage now says only whether a PR is yours to look at: the PR filters
are *Da vedere*, *In attesa*, *Tutte* and *Chase*. *Da vedere* holds every
PR whose next move is yours — a review asked of you, analyzed or not, your
PRs to merge, fix or decide, a reply you owe, a PR not judged yet; you pick
them and ▶ pr-loop decides what to do. Approvabili, Da respingere, Dubbie,
Da rivedere and Da fare are gone, and so is the next-move column: a row
keeps only its link out, and opened it shows what the desk already knows,
with Approva, Chiedi modifiche and Salta a domani when an analysis is there.

In the Browser pane beside the chat the page no longer scrolls sideways:
under 720px *Chiudi il desk* keeps only ⏻ (its words come back to confirm),
the re-read key only its dot, *chat collegata* only its green dot; under
600px the section tabs drop their plain counts and the theme key goes, the
theme staying in ⌘K; the scope name gives way before the section tabs do.
The filters wrap instead of scrolling, and a PR title takes two lines.

## The desk opens at once and only triages — 0.64.0

The desk no longer waits for its analyses: `desk_open` says to open the page
at once, also while the boot runs. The boot triages and analyzes nothing —
the PR grid with its conflict readings, the issue ranking — and says so in
small in the status bar (`triage PR · in corso`) instead of the header. *In
analisi* is gone: a review asked of you that no loop has read sits under *Da
rivedere*, with ▶ pr-loop on the row, and an analysis is the loop's first
step. Approvabili, Da respingere and Dubbie show only while they hold rows,
filled by a loop or by `/pr-nightwork`, which still analyzes overnight. The
mod's notice now also announces a review nobody has read yet. Restart running
desks after the update.

## The page is back — 0.63.0

The wizard of 0.59 is gone, in the pane and on the page: on a desktop the
desk is a web page, and one drawn with terminal elements read as one. The
page is the one before 0.59, tightened for a 13" screen along every critique
the wizard was meant to answer: one header row, a toolbar of its own colour,
tabs that do not look like buttons, striped rows, a row opened in place
instead of a preview below, the log in a drawer at the bottom, the system's
dark theme, *Chiudi il desk* in view. The verdicts the wizard sorted by stay,
as filters: Approvabili, Da respingere, Dubbie, Da chiudere, Per Claude. The
`/desk` pane and `desk_pane` are removed; the skill calls `desk_open` and
opens the page in the Browser pane. The mod's notice no longer counts PRs
read every five: it shows only when a PR comes to review, naming the desk and
who opened it, and every loop row names its repository. A preparation that
failed says why instead of "niente da preparare". Restart running desks
after the update.

## The desk as a wizard — 0.59.0

The desk was redesigned for a 13" screen and for reviewing other people's
PRs in minutes: four sections in one header row, a wizard per section, the
doubtful PRs the only ones that need you, a zoom where details are needed,
no preview and no logs. The analysis gained a structured verdict, the
nightwork became the preparation the desk also runs at boot, reviews and
issue closings became desk clicks the attached chat executes, and the
`desk-band` mod moved into this plugin as the `/desk` pane — uninstall
`desk-band@fporcari` if you had it. Restart running desks and chat listeners
after the update.

## Codex compatibility update — 0.57.0

A batch no longer asks "one at a time or together": several rows picked are a
background batch, analysed by at most four agents at once, that interrupts you
twice — a digest of the proposals, answered once, and the outcome
(`refs/batch.md`). `chatdesk.py park` frees the attached chat while they work,
so a `pr-loop` and an `issue-loop` launched from the same desk no longer queue
behind each other. The protocol for marking rows and closing requests is back
in `git-desk`, *Rows and requests*.


One desk skill, `git-desk`, replaces `pr-desk`, `issue-desk` and
`review-desk`: the page already served Pull request, Issue and Filoni from one
server, so the three skills launched the same page. Invoke `git-desk` instead
of the old names; restart running desks after the update.

Codex one-shot jobs select native profiles: Sol/high for analysis, Sol/medium
for triage, Astra/high for operations. Existing host-specific and shared
environment overrides retain precedence. Attached desks use 50-second waits,
yielding and resuming the same command session instead of starting duplicate
listeners. Runtime guidance names the native browser, title and task tools.
Global/repository instructions override lane defaults; when a merge needs
immediate confirmation, detached work returns `needs-input` without merging.

Aligned with upstream 0.55.1, including organization/folder scopes and the
three-view desk. PR descriptions may follow changes to the approach, with a
warning before invalidating existing review comments; another author's body
requires authorization. The obsolete Bash body guard is removed. Codex can
load shared hook files, but the remaining Claude Skill matcher does not
establish its model gate. Refresh the chat after an installed plugin update.
