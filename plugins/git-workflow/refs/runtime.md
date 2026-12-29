# Host runtime

The workflow semantics are portable. Only the mechanics in this file vary by
host. Global and repository instructions override every skill's default mandate.
On Codex resolve `~/.codex/AGENTS.md` and read `git-workflow.md` beside its
real target before Git/GitHub work. If those instructions require confirmation
immediately before each merge, an invocation, batch selection or desk click
does not waive it: ask then in the attached chat; a detached one-shot returns
`needs-input` without merging.

## Plugin root

`<PLUGIN_ROOT>` is a placeholder, not an environment variable. Resolve it from
the loaded `SKILL.md`: it is the plugin directory containing `skills/`, `refs/`
and `server/`. Replace the placeholder with that absolute path before running a
command. Never assume `CLAUDE_PLUGIN_ROOT`, `CODEX_HOME` or another host-specific
variable in a shared skill.

## The service

Every call to GitHub or Forgejo goes through `gw`, reads included, never
through `gh`, even when `gh` is on PATH: `gw` is what the user allowed, and a
`gh` call can stop a background agent on a permission prompt nobody is
watching. What no verb covers is a GET `gw api <endpoint>`, piped to `jq`. A
job that is not granted `gw api` names the gap in `not_verified` instead.
An agent reads its brief before any reference, so every brief carries the rule:

> Read the service through `gw` only, never `gh`; `gw --help` lists the verbs.

## Questions

Use the host's structured user-input tool when it supports the question. When a
batch needs multi-select and the available tool cannot express it, print the
numbered proposals and accept one compact typed answer such as `1,3 vai; 2 no`.
Never split one batch into several questions merely to fit a tool schema.

## Desks

Start the desk with `--desk pr` and the current host as its one-shot agent
backend; Pull request, Issue and A chi tocca are sections of that one
desk:

```sh
python3 <PLUGIN_ROOT>/server/prdesk.py --desk pr --agent codex
```

Start it in the background with stderr on a log and open the URL of the
`pr desk on http://127.0.0.1:<port>` line it prints — the port is chosen
at bind time (default when free, otherwise one the OS picks, or the running
twin's URL), so no launch configuration may hard-code it.

- Claude Code: call the plugin's `mcp__git-workflow__desk_open` tool and keep
  the session id its answer names for the listener, then open the page at
  once, also while the boot's triage runs. The page opens in the Browser pane beside the chat with
  `mcp__Claude_Browser__preview_start`, `url` set to the printed URL
  (`mcp__Claude_Browser__navigate` does the same once the pane is open);
  without the tool (a host that loads no mods) open it there all the same.
  The Browser pane IS the desk; a pasted link is not it.
  The page is local, served on 127.0.0.1 by the process just started: no
  login, nothing to state or ask first — open it. Not the `launch.json`
  browser-preview recipe: it needs a port known in advance.
- Codex: start the process in a persistent terminal session, then call
  `mcp__codex_app__open_in_codex` with target `{"type":"browser","url":<printed URL>}`.
  The opening URL is local; no login is needed. Use the returned URL, never
  a guessed port. If the tool is unavailable, give the URL to the user.

Use `--agent claude` from Claude Code and `--agent codex` from Codex.
`--agent auto` is the compatibility fallback for a manual launch.

Every one-shot job kind may carry an explicit model profile without changing
the user's global host configuration. The scopes are `ANALYZE` (pr-analyze,
issue-analyze, explain), `TRIAGE` (both triages) and `OPERATION` (detached
pr-loop, issue-loop and orders):

- `GIT_WORKFLOW_<SCOPE>_MODEL` and `GIT_WORKFLOW_<SCOPE>_EFFORT` apply to both;
- `GIT_WORKFLOW_CODEX_<SCOPE>_MODEL` / `_EFFORT` override them for Codex;
- `GIT_WORKFLOW_CLAUDE_<SCOPE>_MODEL` / `_EFFORT` override them for Claude.

Effort accepts the common portable values `low`, `medium`, `high`, `xhigh` and
`max`. With no variables set, Claude jobs default to `opus` — `ANALYZE` and
`OPERATION` at `high`, `TRIAGE` at `medium` — and Codex jobs use `gpt-5.6-sol` for `ANALYZE`/high and `TRIAGE`/medium,
and `gpt-6-astra` for `OPERATION`/high. Host-specific overrides win over
shared overrides, which win over defaults. Claude aliases never enter a
Codex command by default.

## Opening a URL

A verification that serves the PR from its worktree opens **that** URL, never
the instance the user has running:

- Claude Code: `navigate` (or `preview_start` with `url`) on the localhost
  URL the launch recipe printed.
- Codex: open the URL in the browser panel/tool when available; otherwise
  give it to the user and wait.

## Model policy

The model follows the reader of the output. Output a human reads — replies to
reviews, PR bodies, proposals, and the merges and realigns Lane A performs
without asking again — runs at effort `high`: open the launching chat on
Claude `opus` or Codex `gpt-6-astra`, and leave `OPERATION` on its default.
Fable is the exception, not the routine: it draws on a weekly limit of its own
besides the all-models one, and a loop that spawns several `OPERATION` jobs on
it can spend that limit in a night. Use it only when the user asks for a second
opinion — a hard review, a disputed analysis — as one subagent named `fable`
explicitly, never as the chat's or a job's default. Output a schema reads wants `opus`: `ANALYZE` at `high`
(claims verified against the code), `TRIAGE` at `medium` (a classification over
a grid the server already computed). A background subagent spawned for an
analysis is `opus` too, named explicitly in the delegation call rather than
inherited. `sonnet` is not in the palette: a wrong answer on somebody else's PR
is public and has no repair. The profiles enforce the jobs' model; the chat's
is enforced only where the host can: on Claude Code the plugin ships a
PreToolUse hook (`hooks/hooks.json`) that blocks `pr-loop` below Opus or
Fable, fail-closed. Codex can load shared hooks on the tested desktop
installation; the Skill matcher does not establish a native model gate.
Native one-shot profiles select Codex models, and live chats follow host
instructions. A PR's description may be rewritten when the change moved
(`gw api repos/{repo}/pulls/<n> -X PATCH -f body="$(cat <f>)"`); warn the user
first when the rewrite would make existing review comments read as nonsense.
Rewriting another author's description remains outside automatic actions.

The server is detached from the launching conversation. It reads provider
cache, rows and job JSON files by itself; it never starts a model because a
page is open or polling, and at boot it starts only the read-only triage
jobs of the preparation — never an analysis, which is a loop's first step
(`--no-prepare` turns that off); while somebody polls it, it reads the
provider again every 30 minutes and triages what moved (`--refresh-after`). The launching conversation stays
ATTACHED by default: on Claude Code through one persistent `Monitor` running
`chatdesk.py listen`, on Codex through the `chatdesk.py wait --timeout 50` loop, yielding within
60 seconds and resuming the same command session until it returns.
The Monitor dies at the tool's 30-minute cap, and a desk that died with it
died under the user's hands: on that expiry the chat starts `chatdesk.py doze`
as a background shell, which has no cap, keeps the chat attached, and ends at
the next click with `⏰ sveglia` — the one cue to arm the Monitor again. When
the desk itself is gone (`■ desk chiuso`), or the ear fails, the chat runs
`chatdesk.py close` — server terminated, chat retitled ` · closed` — and arms
nothing. A listener refused because another live chat owns the desk is not a
failed ear: that chat reports the owner and closes nothing, and `close` itself
never terminates a desk another live chat listens to.
Each listener passes a stable conversation `--session` and an explicit
`--desk pr|issue|both`; one live conversation owns each desk. While that
heartbeat is fresh the server routes each non-triage click to its owning
conversation, which executes it there (see "Attached chat" in the git-desk
skill). With no chat attached — a detached launch, or a session that ended —
analyze, explain and workflow buttons each start one ephemeral CLI process,
wait through the corresponding job JSON, then let the process exit. Triage
always stays on the independent one-shot agent, and so does any click a
listening chat is not there to take. A request the chat claimed stays its own for the budget the
same click would have had as a one-shot job; past that it reads as stale.

Active jobs expose their elapsed time, phase and sanitized public tool events
through the same JSON. The browser reads that local progress once a second
only while work is running; it never receives thinking blocks or raw command
output.

`--chat` is accepted only so old launch commands do not fail; it has no effect.

## Background delegation

When a workflow explicitly calls for a background subagent, use the host's
internal delegation mechanism: Claude Code's Agent tool in background mode, or
Codex's collaboration/subagent tool. The subagent reports back to the
supervising session and shares its working context. Do not create a user-owned
Codex task/thread for this internal work.

## Telling the user

A batch interrupts the user twice (`refs/batch.md`): when its digest is ready
and when its work is done. Each time, reach him where he is:

- Claude Code: `PushNotification`, a deferred tool — load it with ToolSearch
  before the call. One short line: the loop's tag and what waits for him
  (`PR · digest pronto: 3 da decidere`).
- Codex: no push tool; the chat message and the desk feed line are the
  notice.

Never for anything else: a notification per agent is the noise the batch
exists to remove.

## Dedicated work

A desk click requesting a dedicated issue session is the user's explicit
request for that session.

- Claude Code: create its native spawn-task chip.
- Codex: call `mcp__codex_app__list_projects`, then
  `mcp__codex_app__create_thread` for the exact saved repository project. Use the saved
  repository project and its normal isolated worktree. The issue-work skill
  works in that existing isolated checkout and must not create a nested
  worktree.

If no dedicated-session tool exists, provide the complete prompt for the user
to start manually; do not silently run it in the supervising chat.

## Analysis sub-chat

An issue whose reading is heavy work, or whose fix needs hands on the UI or
on tests (issue-loop, *Step 1*), gets a chat of its own, visible and
steerable, instead of a background subagent whose report the user can only
read. The loop's launch is the user's request for
these sub-chats: start them, do not offer them.

- Claude Code (desktop app): `mcp__ccd_session__start_session`, a deferred
  tool — load it with ToolSearch first. `initiation: "user_asked"`,
  `context: "fresh"`, `use_worktree: true` (the sub-chat may go on to fix the
  issue), title `Issue #<n> · <short title>`. The app refuses a start on a
  turn an automated event began, which is every desk click: then propose the
  same brief with `initiation: "own_initiative"`, so the user starts it with
  one click from its card, and say so on the digest line.
- Codex: `mcp__codex_app__create_thread`, as in *Dedicated work*.
- No session tool (the CLI, a detached one-shot process): fall back to the
  background subagent and say so in one line. Never run the sub-chat's work
  in the supervising chat.

The brief is self-contained: the repository, the issue number and title, the
analyst's verdict JSON verbatim when there is one, and the mandate

> Read `<PLUGIN_ROOT>/skills/issue-work/SKILL.md` and work issue #<n> of
> <owner/repo> in sub-chat mode: stop after the analysis and wait for my go.

A sub-chat does not count against the four background agents of a batch,
and the loop never waits for it: its analysis reaches the desk state like any
other, and its own notes come back to the supervising chat by themselves.

## Loop sessions

Every `pr-loop` and `issue-loop` launched from the desk chat — a ▶ `run`
click, or the command typed there — runs in a child session of its own, never
in the desk chat. The desk chat stays the remote: free for the next click, so
a pr-loop on three PRs, an issue-loop on two issues and another pr-loop on two
PRs run side by side, each in its own chat, under its own key and with its own
claims (`pr-loop` → *When another loop is open*). The click, or the typed command,
is the user's request for that child: start it, do not offer it.

- Claude Code (desktop app): `mcp__ccd_session__start_session`, loaded with
  ToolSearch first, `initiation: "user_asked"`, `context: "fresh"`,
  `use_worktree: true`, title `PR loop · <ns>` or `Issue loop · <ns>`
  (`#1145 #1128`, or `coda` when no numbers were named). A desk click is a
  turn an automated event began, where the app refuses a start: propose the
  same brief with `initiation: "own_initiative"` and say in one line that its
  card starts it. A typed command starts it at once.
- Codex: `mcp__codex_app__create_thread`, as in *Dedicated work*.
- No session tool (the CLI, a detached one-shot process): the loop runs where
  it was invoked, as before; say so in one line.

From a click, the desk chat parks the request before it ends the turn
(`chatdesk.py park … "in sottochat"`), so the row stays locked on `running`
and the next click is taken at once. The child owns that request from then
on: the brief hands it the key, the request id and the desk chat's session
id, and the child closes it with `chatdesk.py result` or `fail` passing
`--session <desk-session-id>` — the ledger matches the click's session, not
the chat that runs the command. Its first move parks the request again
with `--runner "$CLAUDE_CODE_SESSION_ID"` (Codex: `$CODEX_THREAD_ID`), so the
row's ↗ leads to the child instead of the desk chat. A request refused as expired (a loop longer
than the operation budget) is closed by hand instead:
`notify.py --done run:<flow>:<ns> "<report>"`, the click's own key.

The brief is self-contained: the repository and its checkout path, the
loop, `ns` and `batch` as the click or the command gave them, the scope note
if any, the loop's key (git-desk, *The loop's key*), and for a click its
request id and desk session id.
The mandate:

> Read `<PLUGIN_ROOT>/skills/<pr-loop|issue-loop>/SKILL.md` and run it on
> <owner/repo> in loop-session mode with `<ns> batch=<N>`.

In loop-session mode the child is the attached chat for its own loop:
questions, digests and go-aheads happen there, with the user; the desk chat
never relays them. Its batch still uses background agents (`refs/batch.md`),
and an issue-loop child still starts per-issue sub-chats (*Analysis
sub-chat*) — a start the app refuses there comes as a card, as above.

## Lane sessions

`release-cluster` runs one session per item, cut from the default branch or
from the lane it follows. The invocation is the user's request for the lanes
the plan approved.

- Claude Code (desktop app): `mcp__ccd_session__start_session`, loaded with
  ToolSearch first, `initiation: "user_asked"`, `context: "fresh"`,
  `use_worktree: true`, `source_branch` set to the lane's base. Two host
  limits shape the chain:
  - a start is refused on a turn an automated event began, which is every
    turn a lane's report wakes the coordinator on: there the next lane is
    proposed with `initiation: "own_initiative"` and the user starts it from
    its card, or says the word in chat;
  - a card drops `source_branch`, so every brief carries its own base: the
    lane checks that its predecessor's tip is in its base, then
    `git switch -c lane/<n>-<slug> <base>` from wherever the host put it.

  Lanes with no predecessor all start on the user's turn, so the chain only
  ever waits on a card where an order really exists.
- Codex: `mcp__codex_app__create_thread`, as in *Dedicated work*, with the
  same self-basing brief.
- No session tool: one background subagent per lane, in its own worktree
  under `<repo>/.claude/worktrees/`, with the same brief; say so in one line.

## Tester page

The page the tester reads is the one that already exists for the trial
(the collaudo page); never publish a second one. A trial with none gets it
from `project-desk collaudo`, with its data store and its link to the
project's Regia, on the user's go-ahead.

- Claude Code: the existing Artifact. Each item's status and note go through
  its data store (`ArtifactData`, a deferred tool), so the page changes
  without a republish. A page with no data store yet is republished once with
  one, on the user's go-ahead; load the `artifact-capabilities` skill before
  that.
- Codex, or no page: a checklist in the release PR's body, one line per item
  with its status, and the link given to the user to forward.

**The page keeper** is a session of its own, Claude Code only: start it as in
*Lane sessions* (`initiation: "user_asked"`, `context: "fresh"`), but with
`use_worktree: false`, since it writes no code, titled `Collaudo · <repo-short>`.
In its first turn it watches the Artifact's comments (`ArtifactComments`, a
deferred tool) and reads the data store; then the coordinator stops watching
the same Artifact, so a comment reaches one chat only. The coordinator sends
it status lines with `SendMessage` to its session id; it answers the
coordinator only by notes, or by one message when something blocks the
release. Without a session tool, or with no Artifact, there is no keeper:
the coordinator writes the page and reads its comments itself.

## Session metadata

Set a session/task title only when the host exposes a title tool.

- Claude Code: `mcp__ccd_session_mgmt__set_session_title`. It is a deferred
  tool, so it must be loaded with ToolSearch before the call, or declared in
  the `allowed-tools` of the command wrapper that loads the skill. A tool the
  skill does not name is a tool the model never looks for.
- Codex: `mcp__codex_app__set_thread_title`, omitting `threadId` to title
  this chat. Use `CODEX_THREAD_ID` as the stable listener session id.

The desk titles the launching chat so it can be found again in the session
list: `Git desk · <owner/repo> · <YYYY-MM-DD HH:MM>` on opening, date and time
from `date '+%F %H:%M'`, and the same title with ` · closed` appended once the
desk is gone. The triages title theirs by date only.

Missing title support never blocks the workflow.
