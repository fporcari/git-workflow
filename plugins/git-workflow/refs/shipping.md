# From the merge to the live site

Shared by `release` and `release-cluster`: what happens after the release PR
landed. A merge is not a deploy, and a green CI is not a deploy: the release
is live when the site itself says so.

The repository's CLAUDE.md answers in its `## Shipping` section: what starts
the deploy, whether it upgrades the database, the seeds, the help docs, the
live site and whether it is behind a login. Read it before the merge. What it
does not say is asked in one question, and its answers are offered for that
section (his file: only on his yes, in a commit of a PR of its own).

## 1 · The marker, chosen before the merge

Something that exists only in the new commit and reads without a login: a
static resource, a new column in a public endpoint, a version string. Write it
down (`gw release set marker=<url and what to find>`).

## 2 · The deploy

Follow its run to the end: `gw checks <merge-sha>` reads it where the service
reports it as a check of the commit, else the run is where `## Shipping` says.
One blocking wait on its state, never a loop of short sleeps. `pending` is not
a success. A failed run: read the log, say whether it is transient, re-run
once on his word.

**Database**, when the deploy does not upgrade it: migrate and refresh on the
dedicated database the section names, never the default one, which other
sessions run tests on. Then the seeds, at their hour.

**Help docs**, when they are synced apart: dry-run the sync first and show him
every deletion. A `--delete` sync that would drop a file whose stem matches a
folder (`campi.html` beside `campi/`) is the known trap: exclude it or sync
without `--delete`.

## 3 · The check on the site

Fetch the marker on the live site. Present: the release is live, with the
time. Absent: it is not, whatever the CI says. A marker nobody can read
without a login: say what you would open, open it with him, and until then the
release is deployed, not live.

Live: `gw release set step=live`, then every PR and issue that shipped
(`gw release set --item <n> --item <m> status=live`), and only now its entry
on the testers' page goes from **In rilascio** to **Da provare**.

## 4 · When the site is broken

Say it at once, with what you saw, and propose one of two:

- **Go back**, when the site is down, data is at risk or the cause is not
  known within minutes. The release landed as one merge commit, so one commit
  undoes it:

  ```sh
  git fetch origin
  git worktree add -b "revert_<name>" <repo>/.claude/worktrees/revert_<name> origin/<default>
  git -C <repo>/.claude/worktrees/revert_<name> revert -m 1 --no-edit <merge-sha>
  ```

  Then the push, a PR titled `Revert <name>` and its merge, on his go-ahead,
  and the deploy is followed as above.
- **Fix forward**, when the cause is known, small and in one place: a PR on
  the default branch with the `release` label, and a release of its own.

Before going back say what a revert does **not** undo:

- **the database.** Look in the release for model changes, migrations and
  data scripts (`git diff --stat <merge-sha>^1 <merge-sha>`): old code on the
  new schema is his decision, named table by table;
- **the closed issues.** They are open again in fact: reopen the ones that
  must ship again and put them in the open milestone;
- **the merged PRs.** Git holds their commits as merged, so merging them again
  brings nothing: the work comes back by reverting the revert, with the fix on
  top.

The testers' entries of that round go back to **In rilascio**, with a line
that says why.
