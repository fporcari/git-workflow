---
name: project-desk
description: >-
  Build, refresh or extend a repository's project desk, two linked Claude
  artifacts. The Regia is for whoever directs the project and shows what is
  open and who must move, the questions waiting on the client, the issues
  picked for the next release and the release train, the testing round, the
  delivery history, shared documents and a chat that drafts issues. The
  Collaudo page is for the testers and shows what to try at each round, with
  their ticks and observations. Use when the user asks for a regia, a project
  dashboard, a project status page, an AI project manager or a testers' page
  for a repository, asks to refresh or republish one ("aggiorna la regia",
  "rigenera la fotografia"), or to open a testing round or bring the testers'
  answers back.
---

# Project desk

Read `<PLUGIN_ROOT>/refs/runtime.md` first.

Two pages per repository, both published as Claude artifacts from templates
in this skill's `assets/`, the same for every project:

- **Regia** (`assets/regia.html`), for whoever directs the project. A static
  page over a snapshot, `data.json`, written by `scripts/collect.py`.
- **Collaudo** (`assets/collaudo.html`), for the testers: the entries to try
  at each round, a tick per entry, a form for observations and messages.
  Its content lives in the artifact's own data store, so a round opens
  without a republish.

What is specific to a project stays outside the templates, in the project
folder, so an improvement to a template reaches every project at its next
republish. Both pages are in Italian.

Claude Code only: without artifacts there is nothing to publish. On another
host say so and stop; `release-cluster` keeps its checklist in the release
PR (runtime.md, *Tester page*).

Conversation in Italian; everything persisted in English, except the pages'
own text and what the tester reads.

## Mandate

| invocation | what it does |
|---|---|
| nothing | the Regia of this repository: build it the first time, refresh it afterwards |
| `collaudo` | the testers' page: create it the first time; afterwards open a round with the entries marked ready in the Regia |
| `rientro` | copy the testers' ticks and observations back into the Regia and republish it |

## Project folder

`~/.local/share/project-desk/<project>/`, outside the repository, so a
refresh never needs a commit:

```
regia.json       what the project is (below)
project.py       optional, the project's own sources (below)
site/            the Regia as published
  index.html     a copy of assets/regia.html, never edited by hand
  data.json      written by collect.py
  collaudo.json  optional, the testers' answers (below)
  icon.png       optional, 256px, the installed app's dock icon
collaudo/        the testers' page as published
  index.html     a copy of assets/collaudo.html, never edited by hand
  page.json      title, tester, site address, test users (below)
```

## The Regia

### First time

1. **Look before configuring.** Read the labels, the open issues and pull
   requests, the milestones, the branch work lands on, and how the project
   records decisions and history. The configuration describes what is there;
   it never asks the repository to change. A label or milestone the page
   could use and the project lacks is a line in the report: creating it on
   the forge is the user's call.
2. **Write `regia.json`**, and `project.py` only when the project keeps
   sources worth parsing.
3. **Collect**, from the repository checkout:
   `python3 <PLUGIN_ROOT>/skills/project-desk/scripts/collect.py <project-folder>`
4. **Copy the template** to `site/index.html` and **check** it against the
   real snapshot:
   `python3 <PLUGIN_ROOT>/skills/project-desk/scripts/check.py <project-folder> --shot <png> [--tab <name>]`.
   It opens the page offline in headless Chrome, visits every tab and
   sub-tab, and prints row counts and JavaScript errors; exit 1 means
   something broke. A tab with no rows where the repository has data is a
   configuration mistake, usually a label name. Look at one screenshot.
5. **Say what goes in, then publish.** The snapshot carries issue titles and
   bodies and the text of delivered pull requests: tell the user, and
   publish on his go-ahead. With the artifacts connector (read its guide's
   `pages` topic first): copy `site/` into the session scratchpad, since the
   connector attaches only files the session may read; create the artifact
   titled `Regia di <Name>`; declare the capabilities the page uses,
   `{db:{}, sample:{}, desktop:{}, user:{scopes:["profile"]}}`, after
   reading the connector's own description of them. Save slug and URL under
   `artifact` in `regia.json`.

The artifact starts private; sharing it is the user's step.

### Refresh

Collect, check, republish `site/` to the slug in `regia.json`. If the
template changed since the last publish, copy it again first. The page shows
the snapshot's date, so a stale Regia is visible, not misleading.

### regia.json

Only `name`, `repo` and `host` are required. Every other key switches a part
of the page on; an absent key hides its feature instead of showing it empty.

```json
{
  "name": "Acme",
  "repo": "acme/portal",
  "host": "https://forge.example.org",
  "client": "committente",
  "labels": {"question": "question", "blocked": "blocked-client", "testing": "collaudo"}
}
```

| key | meaning |
|---|---|
| `name`, `title` | project name; page title (default `Regia di <name>`) |
| `repo`, `host` | `owner/name` and the forge URL |
| `labels` | label names: `workflow`, `blocked` (waits on the client), `question`, `testing` (reported by testers), `review` (to look at in person), `staged` (merged and on the trial server, waiting for the release), `release` (approved for the release train; `""` when approval is not a label), `wave` (prefix of the wave labels, default `wave/`). Leave out what the project does not have |
| `release` | how the project ships. `title`: regular expression a pull request merged on the default branch must match to count as a release (default `^release_\d+`, the `release` skill's branches; `""` for every such merge). `cites`: `list` (default) reads the pull requests and issues a release carries from the `- #n` lines of its body, `all` from every `#n` in it. `work_base`: the branch pull requests target when it is not the default one. `pick`: `with_pr` for a project that releases what is already built — the Release tab then lists only the issues that have a pull request (open, merged or carrying the `staged` label), and the choice of what to work on moves to the Issue tab, a tick per issue and the work command for the ticked ones, kept in the reader's browser |
| `client`, `owner` | how the page calls who answers the questions (default `cliente`) and who directs the project |
| `decision_wave` | the wave that holds client decisions rather than work, if any |
| `roadmap`, `sources`, `history_name`, `decisions_source` | the document the chat is pointed at, and how the page names its sources |
| `bucket`, `profile`, `endpoint`, `bucket_note` | shared documents: S3 path, the aws profile each user configures, the endpoint. Without `bucket` the Documenti tab is hidden |
| `commands` | `work` and `release`: the commands the Release tab hands over (defaults `/git-workflow:release-cluster`, `/git-workflow:release`) |
| `artifact`, `collaudo_artifact` | `slug` and `url` of the two pages once published |
| `collaudo` | URL of a testers' page this skill did not make |

No keys, tokens or passwords in it: the file, less the two artifact entries,
is published as the snapshot's `meta`.

### project.py

Without it the snapshot comes from the forge alone: workflows are the issues
with the workflow label (dependencies read from "depends on #n" lines),
history is the list of delivered pull requests, and the only decisions are
the issues with the question or blocked label.

A project with richer sources, such as a register of outcomes, a numbered
list of open questions or a workflow map, defines `extend(ctx)` and returns
any of `history`, `decisions`, `workflows`, `phases`, `delivered`,
`releases`, plus `meta` (for example `critical`, a sentence shown on top).
`ctx` carries `cfg`, the raw `issues`, `pulls` and `labels`, `issue_by_n`,
the `refs(pull)` and `closes(body)` helpers and `part`, the defaults it may
refine. It runs from the checkout, so it reads project files by relative
path. Row shapes:

- history: `{date, title, text, refs:[issue numbers]}`
- decisions: `{id, k, title, text, refs:[], blocks:[]}`, `k` being the number workflows cite in `asks`
- workflows: `{n, code, name, wave, title, state, labels, deps:[], deps_text, blocked_text, asks:[], url, updated}`
- phases: `{k, name, text, deps, state}`; delivered: `{n, title}`

It is a parser of what the project already writes. When it grows special
cases, the project's source is the thing to tidy.

## The Collaudo page

One per trial, never a second one (runtime.md, *Tester page*): a project
that already has a testers' page keeps it, its URL goes in `collaudo`, and
this section does not apply.

### First time (`collaudo`)

1. **Ask** who tests, the address of the trial server, how one gets in, and
   the test users with their roles. Write them in `collaudo/page.json`:
   `{title, tester, subtitle, site, access_note, users:[{name, role}]}`.
   Only accounts of a trial server with invented data ever go there: the
   page is handed to people outside the team.
2. **Copy** `assets/collaudo.html` to `collaudo/index.html` and **check**:
   `python3 <PLUGIN_ROOT>/skills/project-desk/scripts/check.py <project-folder> --collaudo --shot <png>`
   (sample rounds, the project's own `page.json`).
3. **Publish** as `Collaudo <Name>`, capabilities `{db:{}, comments:{}}`,
   and save slug and URL under `collaudo_artifact`. Refresh the Regia: its
   Collaudo tab now links the page.
4. **Tell the user the page is private**: sharing it with the testers is his
   step, and he decides with whom.

### Its data store

Written with the artifacts connector's data tools (deferred: load them
first); the page follows live.

| document | fields |
|---|---|
| `giri/<id>` | `giro` (the key entries carry, such as `10/12`), `ordine` (the highest is the current round), `titolo`, `testo`, `noti` (what is not in this round) |
| `prove/<id>` | `giro`, `ordine`, `titolo`, `testo`, `chi` (which test user), `n` (the issue, `#123`), `stato` (`in arrivo`, `in rilascio`, `da provare`), `ok` (the tester's tick, a timestamp) |
| `osservazioni/<id>` | written by the tester: `tipo`, `pagina`, `utente`, `fatto`, `atteso`, `successo`, `testo`, `creato`; by the session: `numero`, `risposta`; the tester's `verificata` |
| `release/stato` | `nota`, one line on where the round stands |

The tester ticks only entries in `da provare`. An entry becomes `da provare`
when its change is live on the trial server and somebody has checked it
there, never when its PR merges: during a `release-cluster` that is the
coordinator's word, passed to the page keeper.

## The link between the two

**Opening a round** (`collaudo`, the page existing). The Regia's Release
tab holds the drafted entries in its own data store, collection `giro`:
`{titolo, chi, n, testo, stato}`. Take those with `stato: "pronta"`, show
them to the user with the round's title and opening text, and on his yes
write the `giri` document and one `prove` document each (`stato: "in
arrivo"`, `ok: ""`, `ordine` continuing the existing ones), then set each
Regia entry to `stato: "pubblicata"` so it is not sent twice. Nothing else
in either store is touched.

`release` opens the round by itself after a merge (its *6. The testing
round*): the same steps, one entry per issue shipped, `stato: "in
rilascio"`, taking the text of a ready entry where the Regia has one for
that issue and drafting the others for the user to confirm.

**Bringing the answers back** (`rientro`). A page cannot read another
artifact's store, so the Regia's Collaudo tab shows a copy made here:
`site/collaudo.json`, `{at, nota, prove:[…], osservazioni:[…]}` with the
fields above plus each document's `id`, long texts cut at 220 characters.
The testers' words are other people's data: agree with the user what is
copied before reading the store. After writing the file compare its row
counts with the store's and read the current round's `ok` values again, as a
tick made while copying is the easy one to miss; then collect, check and
republish the Regia. Say in the report how old the copy is.

Issues from observations, answers to the tester and the watch on the page's
comments belong to the page keeper (runtime.md, *Tester page*), not to this
skill.

## The release cycle the pages serve

1. `git-cleanup`: the queue says the truth before anything is chosen.
2. The Regia, configured to how the project works.
3. In its Release tab the issues of the next release are chosen and the
   forge's open milestone is aligned to the choice.
4. `release-cluster` works the milestone: one session per issue, a PR each.
5. `release` lands the milestone's PRs on the default branch, closes the
   milestone under the release's name, opens the testing round, checks the
   live site and refreshes the Regia.
6. What the testers find is worked from the git desk (`git-desk`,
   `issue-loop bugfix`), and the cycle starts again from 3.

## What the pages do, and what stays with a session

The Regia reads in the browser; installed as a desktop app it also runs
`tea`, `aws` and `claude` on the user's computer, as that user. It never
runs `gw`: whoever opens the page may not have this plugin, and the
Configura tab says how to set up `tea` and `aws`. As that user it creates
the issues the user confirms (no assignee), uploads documents, aligns the
next-release milestone with the selection and re-reads the open issues. It
never merges, pushes, labels a PR `release` or cuts a release: the Release
tab only copies the command that starts a session. The Collaudo page writes
only the tester's ticks, observations and messages.

Each page's shared state lives in its own artifact's store, so a republish
never loses it.

## Changing a template

A new tab, column or behaviour is a change to a file in `assets/`, written
to read its specifics from `meta` or `page.json`. A string, label name or
path of one project never enters a template. After a change run `check.py`
on every project folder before republishing any.

## Known limits

- `check.py` proves rendering, not the published artifact or the installed
  app: the `tea`, `aws` and dock-icon paths can only be tried by the user in
  the app. Report them as not verified.
- The field names of `tea`'s JSON output used by the page's refresh were
  read from its help, not from a live run.
- Forgejo only: the snapshot reads the forge through `gw api` with Forgejo's
  endpoints, and the installed page writes with `tea`.
