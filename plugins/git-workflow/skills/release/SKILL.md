---
name: release
description: >-
  Cut a release in a repository whose merges the user handles himself. Every
  open PR of the release's milestone, and every one labelled `release`, is
  merged into a fresh `release_<ddmmyyHHMM>` branch cut from the default
  branch, one PR goes from it to the default branch and, on the user's
  go-ahead, lands with a merge commit, so the default branch moves once per
  release. The milestone is then closed under the release's name, the testing
  round is opened on the testers' page and the live site is checked before
  anything is given to try.
disable-model-invocation: true
---

# Release

Read `<PLUGIN_ROOT>/refs/runtime.md` first.

Invoking this skill is the user's statement that he handles the merges of the
repository: the default branch moves only through release branches. Pull
requests exist to work in parallel, the user's and the collaborators' alike.

What goes in is the user's word, given in one of two ways:

- **The milestone.** The next release is the open milestone: he chose its
  issues, in the project's Regia or on the forge, and an open PR in it is
  the work on one of them (`release-cluster` puts it there after its check,
  `issue-loop` when it opens it).
- **The `release` label**, on any PR outside the milestone: a
  collaborator's PR, a fix that came up at the last minute. `pr-loop` is
  where a PR gets labelled.

A repository with no open milestone releases on the label alone.

**His own PRs go in by default**, so that none of them ages: on a repository
whose CLAUDE.md says `release-train: yes`, `gw pr create` puts each in the
open milestone, or under the label when there is none. One stays out only on
his word (`--hold "<why>"`), and the next plan names it again.

## The ledger

The release in progress lives in a file, not in this chat: `gw release show`.
Write it as things happen, one command each, so a compacted chat or a new
session goes on from there:

```sh
gw release set step=build name=<name> base_sha=<sha>       # the release
gw release set --item <pr> status=in sha=<head merged>     # each PR
```

**Read it first.** A ledger with a `step` past `lanes`, or an `open_release`
in the plan, is a release somebody started: say where it stopped and go on
from that step. Never cut a second branch beside it, unless he says to drop
the first.

## 1. What goes in

```sh
gw release plan [--milestone "<title>"]
gw api repos/{repo}/branch_protections
gw label ensure release --color 0e8a16 --description "Approved: goes into the next release branch"
```

Run the plan from the checkout: it fetches the default branch and the PR
heads. Several milestones open and none named: it lists them; ask which. Its
facts are not recomputed by hand:

- `pulls[]`, the open PRs of the milestone and those labelled `release`.
  `state` is `in`; `out` with its reason (another base, a draft); or `ask`,
  where a reviewer asked for changes or a check fails: name it with its
  reason, and he says in or out.
- `merge` and `conflicts[]`: what the build below will meet, each file with
  its `kind` (`generated`, `prose`, `code`) and the PRs it conflicts `with`,
  none when it is the default branch. A `code` conflict is settled now, not
  at the build: drop one of the two, or realign the PR first (`pr-loop` A3).
- `uncovered[]`: open issues of the milestone that no PR closes. They do not
  ship, and he hears it now, by number, not after the merge.
- `left_out[]`: his own open PRs that neither the milestone nor the label
  puts in, on any base. Each one gets a fate now, his word, with the one you
  propose: **in** (`gw pr edit <n> --milestone "<title>"`, or
  `--add-label release`), **closed** as superseded
  (`gw pr close <n> --body-file <f>`), or **out of this one**, with the
  reason in the report. A PR of his that is `out` in `pulls[]`, a draft or
  one on another base, is asked about the same way. After a change, run the
  plan again.
- `for_the_tester`: the PR still carries `needs-verification`. **It ships all
  the same**: the tester is who verifies it, so it gets an entry of its own in
  the round (step 6). Never hold a release for that label.

Nothing `in` and nothing in `left_out`: stop, there is nothing to release.

A protection rule on the default branch that asks for an approval
(`required_approvals` above 0) or keeps a merge whitelist without him would
refuse the release PR at the end. Say it now, with the setting to change:
required approvals 0, merge whitelist with him alone. The release is built
all the same; only the merge waits for the setting.

Show the plan and ask **once**: the `ask` rows, the conflicts, the uncovered
issues, the fate of his PRs left out. With none of the four, say what goes in
and build.

## 2. The branch

Build it in a throwaway worktree, so the user's checkout stays where it is:

```sh
name=release_$(date +%d%m%y%H%M)
tree=<repo>/.claude/worktrees/$name
git worktree add -b "$name" "$tree" origin/<default>
gw release set step=build name="$name" worktree="$tree" base_sha=<base_sha of the plan>
```

Then each PR, in order, from the head the plan read and fetched:

```sh
git -C "$tree" merge --no-ff --no-edit -m "Merge PR #<n>: <title>" pr/<n>
gw release set --item <n> status=in sha="$(git rev-parse pr/<n>)"
```

The repository's commit hook runs on every merge commit; never `--no-verify`.
A hook that fails: `git -C "$tree" merge --abort`, and the PR is left out with
the hook's output. A PR left out stays open, labelled or in the milestone, for
the next release (`gw release set --item <n> status=out note="<why>"`).

A conflict is read before anything is decided
(`git -C "$tree" diff --name-only --diff-filter=U`):

- **Generated files.** The repository's CLAUDE.md declares them, one line each,
  `release-generated: <glob>... <- <command>`. `git add` them as they stand:
  the rebuild below replaces them before anything leaves the machine.
- **Prose**, Markdown and the like: show the user each conflicting hunk, both
  sides and the resolution you would make, usually both sides kept in the
  file's own order. Resolve it only on his go-ahead; otherwise abort and leave
  the PR out.
- **Anything else**: `merge --abort`, the PR is left out with its conflicting
  files. That conflict belongs to the PR, against the default branch once this
  release has landed (`pr-loop` A3).

Resolve line by line, never by string index (`pr-loop` A3 says why), then
commit the merge with its message unchanged.

After the last PR, run each declared `release-generated` command once in the
release worktree and commit what it changed as `Rebuild generated files`. Then
`git -C "$tree" grep -nE '^(<<<<<<<|>>>>>>>) '` must find nothing.

Nothing merged: remove the worktree and the branch, and stop.

## 3. The tests

Before anything leaves the machine, run the repository's tests on the release
worktree, the way its CLAUDE.md says, including what it says about running
them from a worktree. A red test is shown to the user with its output, next
to whether it already fails on the default branch; the push waits for his
word. A CLAUDE.md that names no tests: say so in the report, never invent a
command.

## 4. The release PR

```sh
git -C "$tree" push -u origin "$name"
gw pr create --title "$name" --head "$name" --assignee @me --body-file <f>
gw release set step=pr pr=<release>
```

The body, in English and with no tool attribution:

- one line per included PR: `- #<n> <title> (@<author>)`;
- `Fixes #<i>` for every issue an included PR `closes` in the plan: the
  release PR is the one that reaches the default branch, so it is the one that
  closes them;
- the PRs left out, each with its reason.

## 5. The merge

Between the build and the go-ahead the world moved. Read it back, right before
asking:

```sh
gw release status
```

- **`moved` on a PR**: somebody pushed after it was merged in. That commit is
  not in the release: merge the new head (`git fetch origin
  +refs/pull/<n>/head:refs/remotes/pr/<n>`), write its new `sha`, run the
  tests again and push, or leave it for the next release on his word.
- **`base_moved`**: the default branch is not the one the tests ran on. Merge
  `origin/<default>` into the release branch, test again, push, and write the
  new `base_sha`.
- **`release.checks`**: `failure` is shown like a red test; `pending` is
  waited for. `null` means the repository runs none on a PR: step 3 was the
  only check, and the question below says so.

Choose the marker now (`<PLUGIN_ROOT>/refs/shipping.md`, step 1).

Show the user the release: the PR link, what went in, what was left out and
why, the issues it closes, the tests. Ask right before merging; the go-ahead
covers this release only.

```sh
gw pr merge <release> --delete-branch
gw release set step=deploy merge_sha=<its merge_commit>
```

Never `--squash`: the included PRs read as merged only while their own head
commits reach the default branch unchanged, and one merge commit is what a
way back undoes.

A merge the service refuses is never retried with `force_merge` or any other
admin bypass. Give the user the link and the refusal, and name the setting
step 1 checked: the milestone and the label are the approval, so the default
branch wants no required approval and a merge whitelist with him alone.

Then `gw release status` again. GitHub marks each included PR merged; Forgejo
does when the repository has "autodetect manual merge" on. For one still open:

- **`landed: true`**: all it holds is on the default branch. Close it by hand,
  pointing at the release:

  ```sh
  gw pr comment <n> --body "Shipped in <name> (#<release>)."
  gw api repos/{repo}/pulls/<n> -X PATCH -f state=closed
  ```

- **`landed: false`**: it got a commit after the build. **Never close it**:
  what shipped is an earlier head. Leave it open for the next release, and
  tell him which commits are missing (`git log origin/<default>..pr/<n>`).
- **`landed: null`**: the clone cannot say. Leave it open and say so.

Take `needs-verification` off the PRs that landed (`gw pr edit <n>
--remove-label needs-verification`): the round holds that check now. Delete
the head branches of the user's own PRs that landed; the collaborators' belong
to them. Then `git worktree remove "$tree" --force`.

With a milestone, close it under the release's name, so the forge keeps
what shipped in which release:

```sh
gw milestone close "<title>" --rename "$name" --carry
```

What did not ship (an issue no PR covered, a PR left out) is carried to a
new open milestone with the old title: the next release starts from it. The
answer's `carried` lists those items.

**A branch that follows the default one.** When the repository's CLAUDE.md
says another branch is realigned after a release (a test server's branch, for
instance), do it the way it says, in a worktree of its own and with its own
PR, and ask before that merge too. A repository that names none has none.

## 6. The testing round

A release that reaches a trial is something somebody has to try. With the
artifacts connector and a project desk for the repository
(`<PLUGIN_ROOT>/skills/project-desk/SKILL.md`; a `collaudo` URL or a
`collaudo_artifact` in its `regia.json`), open the round on the testers'
page as that skill's *Opening a round* says:

- one entry per issue the release closed, and one per included PR that
  closes none;
- a PR that was `for_the_tester` has its entry say what to verify, step by
  step: nobody else has;
- the text is the entry he marked ready in the Regia for that issue, when
  there is one; otherwise draft it from the issue and the PR, in the
  tester's words: what changed, where to look, with which test user. Show
  him the drafts with the round's title before writing them;
- every entry starts **In rilascio**. It becomes **Da provare** only when
  the change is seen on the trial site (step 7). A merge is not a deploy.

No testers' page yet: offer `project-desk collaudo`, which creates it, and
open the round there on his yes. No artifacts connector, or no project
desk: put the same list in the release PR's body as a checklist, and say
so.

## 7. Live

Follow `<PLUGIN_ROOT>/refs/shipping.md` from its step 2: the deploy to its
end, the marker on the site, then the round's entries to **Da provare**. The
release is not over at the merge, and this skill does not end there. Inside
`release-cluster` that is its steps 5 and 6. A site that comes up broken: the
same file, *When the site is broken*.

With a project desk, its Regia still shows the milestone as open: refresh it
(`project-desk`, *Refresh*), asking in the same question as the round's
drafts.

Then `gw release done`: the ledger is archived, and what is not live opens the
next one.

## 8. Report

In Italian, short: the release name and PR link, the PRs that went in, the ones
left out with their reason, the conflicts resolved and how, the tests, the
issues closed, any included PR still open after the merge and why, the
milestone as it was closed and what was carried over, the deploy and the
marker with its time, and the testing round: where it is, how many entries,
which ones nobody had verified before.
