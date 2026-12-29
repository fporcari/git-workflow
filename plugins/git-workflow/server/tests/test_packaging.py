"""Cross-host packaging invariants, without either host installed."""

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[2]
REPOSITORY = Path(__file__).resolve().parents[4]


class Packaging(unittest.TestCase):
    def manifest(self, host):
        return json.loads((PLUGIN / (".%s-plugin" % host) / "plugin.json").read_text())

    def test_codex_runtime_names_native_tools_and_respects_merge_instructions(self):
        runtime = (PLUGIN / 'refs/runtime.md').read_text()
        for tool in ('mcp__codex_app__open_in_codex', 'mcp__codex_app__set_thread_title',
                     'mcp__codex_app__list_projects', 'mcp__codex_app__create_thread'):
            self.assertIn(tool, runtime)
        self.assertIn('read `git-workflow.md`', runtime)
        self.assertIn('needs-input', runtime)
        desk = (PLUGIN / 'skills/git-desk/SKILL.md').read_text()
        self.assertIn('--timeout 50', desk)
        self.assertIn('resume that same process', desk)
        self.assertNotIn('--timeout 540', desk)
        loop = (PLUGIN / 'skills/pr-loop/SKILL.md').read_text()
        self.assertLess(loop.index('mandatory confirmation'), loop.index('# Lane A'))

    def test_host_manifests_share_identity_and_base_version(self):
        claude = self.manifest("claude")
        codex = self.manifest("codex")
        self.assertEqual(claude["name"], codex["name"])
        self.assertEqual(claude["version"].split("+", 1)[0],
                         codex["version"].split("+", 1)[0])

    def test_both_marketplaces_resolve_to_the_shared_plugin(self):
        claude = json.loads(
            (REPOSITORY / ".claude-plugin" / "marketplace.json").read_text())
        codex = json.loads(
            (REPOSITORY / ".agents" / "plugins" / "marketplace.json").read_text())
        claude_path = REPOSITORY / claude["plugins"][0]["source"]
        codex_path = REPOSITORY / codex["plugins"][0]["source"]["path"]
        self.assertEqual(claude_path.resolve(), PLUGIN)
        self.assertEqual(codex_path.resolve(), PLUGIN)

    def test_every_skill_description_is_a_plain_yaml_scalar(self):
        """An unquoted `: ` inside the description breaks the frontmatter for
        a strict YAML reader; issue-loop shipped one in 0.57.0."""
        for path in (PLUGIN / "skills").glob("*/SKILL.md"):
            line = next(l for l in path.read_text().splitlines()
                        if l.startswith("description:"))
            value = line.split(":", 1)[1].strip()
            if value[:1] in ("'", '"', "|", ">"):
                continue
            self.assertNotIn(": ", value, path.parent.name)
            self.assertNotIn(" #", value, path.parent.name)

    def test_every_shared_skill_has_codex_metadata(self):
        for skill in (PLUGIN / "skills").iterdir():
            if skill.is_dir():
                self.assertTrue((skill / "SKILL.md").is_file(), skill.name)
                self.assertTrue((skill / "agents" / "openai.yaml").is_file(),
                                skill.name)

    def test_shared_skills_do_not_depend_on_host_runtime_symbols(self):
        forbidden = ("CLAUDE_PLUGIN_ROOT", "$ARGUMENTS", "AskUserQuestion",
                     "spawn_task", "set_session_title", "set_thread_title",
                     "create_thread", "spawn_agent")
        for path in (PLUGIN / "skills").glob("*/SKILL.md"):
            text = path.read_text()
            for token in forbidden:
                self.assertNotIn(token, text, "%s in %s" % (token, path.name))

    def test_background_delegation_is_not_a_codex_task(self):
        runtime = (PLUGIN / "refs" / "runtime.md").read_text()
        desk = (PLUGIN / "skills" / "git-desk" / "SKILL.md").read_text()
        self.assertIn("Codex's collaboration/subagent tool", runtime)
        self.assertIn("Codex task/thread", runtime)
        self.assertNotIn("Codex: a task", desk)

    def test_the_title_tool_has_a_host_mapping(self):
        """Host-neutral skills need the mapping to live somewhere, and
        Claude's title tool is deferred: unnamed is never loaded."""
        runtime = (PLUGIN / "refs" / "runtime.md").read_text()
        self.assertIn("mcp__ccd_session_mgmt__set_session_title", runtime)
        self.assertIn("ToolSearch", runtime)

    def test_claude_commands_are_only_thin_host_wrappers(self):
        """Both triages run their model half in a background subagent and
        title their session: a wrapper that allows neither contradicts the
        skill it loads."""
        for name in ("pr-triage", "issue-triage"):
            wrapper = (PLUGIN / "commands" / ("%s.md" % name)).read_text()
            self.assertIn("CLAUDE_PLUGIN_ROOT", wrapper, name)
            self.assertIn("skills/%s/SKILL.md" % name, wrapper, name)
            allowed = next(line for line in wrapper.splitlines()
                           if line.startswith("allowed-tools:"))
            for tool in ("Agent", "mcp__ccd_session_mgmt__set_session_title"):
                self.assertIn(tool, allowed, "%s in %s" % (tool, name))

    def test_the_nightworks_are_explicit_read_only_and_one_side_each(self):
        """They run unattended at night: nothing may start one by itself, no
        job they start may write, and the PR and issue sides stay apart."""
        for module in ("nightwork.py", "preparation.py"):
            source = (PLUGIN / "server" / module).read_text()
            self.assertNotIn("operation(", source, module)
        for kind in ("pr", "issue"):
            name = "%s-nightwork" % kind
            skill = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            wrapper = (PLUGIN / "commands" / ("%s.md" % name)).read_text()
            self.assertIn("disable-model-invocation: true", skill, name)
            self.assertIn("disable-model-invocation: true", wrapper, name)
            self.assertIn("skills/%s/SKILL.md" % name, wrapper, name)
            self.assertIn("--kind %s" % kind, skill, name)
            self.assertTrue((PLUGIN / "evals" / ("%s-not-auto" % name)).is_dir(), name)

    def test_the_desk_opens_in_the_browser_pane_not_as_a_link(self):
        """The port is known only at bind time, so no launch.json recipe can
        open the pane; the tool that does must be named in full, and the
        skills must say the pane is the deliverable."""
        runtime = (PLUGIN / "refs" / "runtime.md").read_text()
        self.assertIn("mcp__Claude_Browser__preview_start", runtime)
        for name in ("git-desk",):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("Browser pane", text, name)
            self.assertIn("link", text, name)

    def test_the_desks_title_their_chat_and_mark_it_closed(self):
        """A desk chat is found again by its title — kind, repo, date and
        time — and read as spent once the desk is gone."""
        for name in ("git-desk",):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("<YYYY-MM-DD HH:MM>", text, name)
            self.assertIn("` · closed`", text, name)
            self.assertIn("desk chiuso", text, name)

    def test_analysis_schema_is_valid_json(self):
        schema = json.loads(
            (PLUGIN / "server" / "schemas" / "pr-analysis.json").read_text())
        self.assertEqual(schema["type"], "object")
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("author", schema["required"])
        self.assertIn("problem", schema["required"])

    def test_the_schemas_admit_every_key_the_server_persists(self):
        """`additionalProperties: false` plus a constrained-output agent: a key
        the schema lacks is dropped in silence before the server sees it."""
        single = json.loads(
            (PLUGIN / "server" / "schemas" / "pr-analysis.json").read_text())
        batch = json.loads(
            (PLUGIN / "server" / "schemas" / "triage-result.json").read_text())
        batch_props = batch["properties"]["prs"]["items"]["properties"]
        for schema in (single, batch["properties"]["prs"]["items"]):
            self.assertEqual(set(schema["properties"]), set(schema["required"]))
            self.assertIn("null", schema["properties"]["plan"]["type"])
        for key in ("n", "author", "problem", "history", "propose", "draft",
                    "verified", "not_verified", "plan"):
            self.assertIn(key, single["properties"])
            self.assertIn(key, batch_props)

    def test_no_skill_calls_the_service_behind_gw(self):
        """`gh` answers for GitHub alone: on a Forgejo checkout a skill that
        calls it reads nothing, and nothing reads as nothing to do."""
        call = re.compile(r"\bgh (?:pr|api|issue|repo|search|label|run|release)\b")
        for path in [*(PLUGIN / "skills").rglob("*.md"), *(PLUGIN / "refs").rglob("*.md")]:
            self.assertEqual(call.findall(path.read_text()), [], path)

    def test_the_analyses_and_their_briefs_rule_gh_out(self):
        """No `gh` command in a skill is not enough: an agent told that `gh` is
        on PATH picks it, and stops on a permission prompt."""
        for path in ("skills/pr-analyze/SKILL.md", "skills/issue-analyze/SKILL.md", "refs/runtime.md"):
            text = " ".join((PLUGIN / path).read_text().split())
            self.assertIn("through `gw` only, never `gh`", text, path)
        self.assertIn("*The service*", (PLUGIN / "refs" / "batch.md").read_text())

    def test_the_headless_analysis_cannot_write_through_gh(self):
        """`gh api` and `gw api` accept -X POST: an allowlist that grants one
        grants the merge too, and this agent is read-only."""
        import sys
        sys.path.insert(0, str(PLUGIN / "server"))
        import jobs
        for tools in (jobs.READ_TOOLS, jobs.TRIAGE_TOOLS):
            self.assertNotIn("Bash(gh ", tools)
            granted = set(re.findall(r"Bash\(gw [^)]*\)", tools))
            self.assertEqual(granted & set(jobs.WRITE_TOOLS.split(",")), set())
        for verb in ("gw repo", "gw checks", "gw pr queue", "gw pr view", "gw pr probe",
                     "gw pr snapshot", "gw pr files", "gw pr diff", "gw issue view"):
            self.assertIn("Bash(%s:*)" % verb, jobs.READ_TOOLS, verb)
        self.assertNotIn("Bash(gw api", jobs.READ_TOOLS)
        for verb in ("gw pr create", "gw pr edit", "gw pr comment", "gw pr reply", "gw issue create",
                     "gw issue edit", "gw issue comment", "gw label", "gw api -X POST"):
            self.assertIn("Bash(%s:*)" % verb, jobs.WRITE_TOOLS, verb)

    def test_pr_analysis_has_a_verified_procedural_fast_path(self):
        text = (PLUGIN / "skills" / "pr-analyze" / "SKILL.md").read_text()
        for rule in ("procedural refresh", "reviewed commit oid",
                     "never trust a merge commit message", "Do not fetch",
                     "tree is never evidence"):
            self.assertIn(rule, text, rule)
        self.assertIn("git diff <reviewed-oid>..<head-oid> --", text)

    def test_the_decision_block_is_not_a_copy_paste_fence(self):
        """The three labels are what he scans; a fence flattens them and
        offers a copy nobody wants."""
        for name in ("pr-analyze", "pr-loop"):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("**Proposta** ·", text, name)
            self.assertIn("code fence", text, name)

    def test_the_worktree_protocol_has_one_home(self):
        traps = (PLUGIN / "refs" / "worktree-traps.md").read_text()
        for rule in ("PYTHONPATH", "GENRO_GNRFOLDER", "git stash",
                     "Do NOT fork", "Fixes #"):
            self.assertIn(rule, traps, rule)
        for name in ("pr-loop", "issue-loop", "issue-work"):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("refs/worktree-traps.md", text, name)
            self.assertNotIn("worktrees share one stash stack", text,
                             "%s copies the traps instead of citing them" % name)

    def test_the_issue_decision_blocks_are_not_fences_either(self):
        for name in ("issue-analyze", "issue-loop"):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("**Proposta** ·", text, name)
            self.assertIn("code fence", text, name)

    def test_the_cleanup_is_explicit_and_writes_only_what_was_approved(self):
        """It closes and relabels on the forge: nothing starts it by itself,
        every candidate is read before it is proposed, and somebody else's
        PR is never closed on the facts alone."""
        skill = (PLUGIN / "skills" / "git-cleanup" / "SKILL.md").read_text()
        self.assertIn("disable-model-invocation: true", skill)
        self.assertLess(skill.index("git fetch origin --prune"), skill.index("bin/gw cleanup"))
        self.assertLess(skill.index("## Step 2"), skill.index("## Step 4 — One proposal"))
        self.assertLess(skill.index("## Step 4 — One proposal"), skill.index("gw issue close <n>"))
        self.assertIn("**Read every candidate before proposing it.**", skill)
        self.assertIn("An `in_trial` issue is never proposed for closing", skill)
        self.assertIn("the row never says close", skill)
        self.assertIn("The rules are the repository's, never this skill's", skill)
        self.assertNotIn("gw pr merge", skill)
        self.assertTrue((PLUGIN / "evals" / "git-cleanup-not-auto").is_dir())
        gw = (PLUGIN / "server" / "gw.py").read_text()
        self.assertIn('"--theirs"', gw)

    def test_the_release_is_explicit_gated_and_never_squashed(self):
        """A squash would leave every included PR open, and a protection
        that asks for an approval is named before the release is built."""
        skill = (PLUGIN / "skills" / "release" / "SKILL.md").read_text()
        self.assertIn("disable-model-invocation: true", skill)
        self.assertNotIn("grep -qx 'release-train: yes' CLAUDE.md", skill)
        self.assertLess(skill.index("gw api repos/{repo}/branch_protections"), skill.index("## 2. The branch"))
        self.assertIn("gw pr merge <release> --delete-branch", skill)
        self.assertNotIn("--squash", skill.replace("Never `--squash`", ""))
        self.assertIn("is never retried with `force_merge`", skill)
        self.assertIn("`release-generated: <glob>... <- <command>`", skill)
        self.assertLess(skill.index("## 3. The tests"), skill.index("push -u origin"))
        loop = (PLUGIN / "skills" / "pr-loop" / "SKILL.md").read_text()
        self.assertIn("`release-train: yes`", loop)
        self.assertIn("correggo io e approvo", loop)
        self.assertIn("gw pr verified <n> --sha <head>", loop)

    def test_the_release_cluster_asks_the_path_first_and_verifies_live(self):
        """The Demetra run of 2026-11-12: the shipping path learnt at merge
        time, a green CI announced as a release, a docs sync that deleted."""
        skill = (PLUGIN / "skills" / "release-cluster" / "SKILL.md").read_text()
        self.assertIn("disable-model-invocation: true", skill)
        self.assertLess(skill.index("## 2 · The shipping path"),
                        skill.index("## 3 · The lanes"))
        self.assertLess(skill.index("## 6 · Verify on the live site"),
                        skill.index("## 7 · The tester page"))
        self.assertIn("**Da provare** only after step 6", skill)
        shipping = (PLUGIN / "refs" / "shipping.md").read_text()
        self.assertIn("a green CI is not a deploy", shipping)
        self.assertIn("dry-run the sync first", shipping)
        self.assertLess(shipping.index("## 1 · The marker"), shipping.index("## 2 · The deploy"))
        self.assertIn("refs/shipping.md", skill)
        self.assertIn("**never push, never open a PR, never merge**", skill)
        self.assertIn("<PLUGIN_ROOT>/refs/worktree-traps.md", skill)
        self.assertIn("<repo>/.claude/worktrees/", skill)
        self.assertNotIn("--squash", skill)
        self.assertTrue((PLUGIN / "evals" / "release-cluster-not-auto").is_dir())
        runtime = (PLUGIN / "refs" / "runtime.md").read_text()
        self.assertIn("## Lane sessions", runtime)
        self.assertIn("a card drops `source_branch`", runtime)
        self.assertIn("## Tester page", runtime)
        self.assertIn("## The page keeper", skill)
        self.assertIn("**Write the page only on the coordinator's word**", skill)
        self.assertIn("this chat stops watching the page", skill)
        self.assertIn("the coordinator stops watching", runtime)

    def test_the_milestone_is_the_release_s_scope_from_cluster_to_testing_round(self):
        """The cluster reads the milestone and opens a PR per lane only after
        its check; the release lands those PRs, closes the milestone under
        its own name without dropping what did not ship, and opens the
        round, where nothing is to try before the site check."""
        cluster = (PLUGIN / "skills" / "release-cluster" / "SKILL.md").read_text()
        release = (PLUGIN / "skills" / "release" / "SKILL.md").read_text()
        desk = (PLUGIN / "skills" / "project-desk" / "SKILL.md").read_text()
        self.assertIn('gw milestone view "<title>"', cluster)
        self.assertIn("never a queue the skill builds by itself", cluster)
        self.assertLess(cluster.index("never push it as is"), cluster.index('git push -u origin "${lane}"'))
        self.assertIn('--milestone "<title of the milestone>"', cluster)
        self.assertIn("skills/release/SKILL.md` on the milestone", cluster)
        self.assertLess(release.index('gw release plan'), release.index("## 2. The branch"))
        self.assertIn("the open PRs of the milestone", release)
        self.assertIn("those labelled `release`", release)
        self.assertLess(release.index("gw pr merge <release> --delete-branch"),
                        release.index('gw milestone close "<title>" --rename "$name" --carry'))
        self.assertLess(release.index("## 5. The merge"), release.index("## 6. The testing round"))
        self.assertIn("A merge is not a deploy.", release)
        self.assertIn("Show\n  him the drafts", release)
        self.assertIn("*6. The testing\nround*", desk)
        self.assertIn("## The release cycle the pages serve", desk)

    def test_the_user_s_own_prs_never_stay_behind_unnamed(self):
        """Seven of his PRs grew old outside a milestone nobody compared them
        with, until newer decisions had superseded them all."""
        release = " ".join((PLUGIN / "skills" / "release" / "SKILL.md").read_text().split())
        cluster = " ".join((PLUGIN / "skills" / "release-cluster" / "SKILL.md").read_text().split())
        traps = (PLUGIN / "refs" / "worktree-traps.md").read_text()
        self.assertIn("**His own PRs go in by default**", release)
        self.assertLess(release.index("`left_out[]`"), release.index("## 2. The branch"))
        self.assertIn("the fate of his PRs left out", release)
        self.assertLess(cluster.index("`left_out`"), cluster.index("His word starts step 2."))
        self.assertIn('`--hold "<why>"`', traps)

    def test_a_release_drops_no_commit_and_ends_on_the_live_site(self):
        """A commit pushed after the build must not be closed as shipped; the
        label for a verification never holds a release, the tester does it;
        and the merge is not the end: site check, way back, one ledger."""
        release = (PLUGIN / "skills" / "release" / "SKILL.md").read_text()
        cluster = (PLUGIN / "skills" / "release-cluster" / "SKILL.md").read_text()
        shipping = (PLUGIN / "refs" / "shipping.md").read_text()
        flat = " ".join(release.split())
        merge = release.index("gw pr merge <release> --delete-branch")
        self.assertLess(release.index("gw release status"), merge)
        self.assertLess(merge, release.rindex("gw release status"))
        self.assertIn("it got a commit after the build. **Never close it**", flat)
        self.assertIn("Never hold a release for that label", flat)
        self.assertNotIn("<scratch>", release)
        self.assertNotIn("git restore", release)
        self.assertLess(release.index("## 6. The testing round"), release.index("## 7. Live"))
        self.assertIn("revert -m 1", shipping)
        for skill in (release, cluster):
            self.assertIn("refs/shipping.md", skill)
            self.assertIn("gw release show", skill)
            self.assertIn("gw release done", skill)
        self.assertIn("never retried, never asked\n  one by one", cluster)
        traps = (PLUGIN / "refs" / "worktree-traps.md").read_text()
        self.assertIn('--milestone "<title>"', traps)

    def test_the_project_desk_templates_stay_project_neutral(self):
        """A string of one project left in a template reaches every other
        project at its next republish; and a page of issue bodies or a
        second testers' page is never published unasked."""
        skill = PLUGIN / "skills" / "project-desk"
        for name in ("regia.html", "collaudo.html"):
            text = (skill / "assets" / name).read_text().lower()
            for word in ("demetra", "softwell", "teamset", "genro"):
                self.assertNotIn(word, text, "%s in %s" % (word, name))
            # whoever opens a page may not have the plugin: it runs tea, never gw
            self.assertIsNone(re.search(r"\bgw\b", text), name)
        text = " ".join((skill / "SKILL.md").read_text().split())
        self.assertIn("publish on his go-ahead", text)
        self.assertIn("never a second one", text)
        self.assertIn("sharing it with the testers is his step", text)
        for script in ("collect.py", "check.py"):
            self.assertIn("scripts/%s" % script, text, script)

    def test_the_wide_bug_mode_states_its_gate(self):
        """One go-ahead over many PRs is safe only because a bug rarely
        carries a decision — so the mode must exclude the ones that do, out
        loud."""
        text = (PLUGIN / "skills" / "issue-loop" / "SKILL.md").read_text()
        self.assertIn("bugfix", text)
        for gate in ("no open decision", "DEFECT", "SINGLE-PHASE",
                     "said out loud"):
            self.assertIn(gate, text, gate)

    def test_no_skill_writes_a_shortlist_or_a_grid_back(self):
        """Both are the desk's: computed on every read (shortlist) or
        published on the press (grid). A model copy of either was one more
        thing to keep in sync, and it drifted."""
        for name in ("issue-triage", "git-desk", "pr-triage"):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertNotIn('"shortlist": {', text, name)
            self.assertNotIn('"grid": {', text, name)

    def test_the_row_and_request_protocol_lives_where_the_loops_point(self):
        """The loops defer the notify.py flags to the desk skill; the
        sections they name vanished once without anybody noticing."""
        desk = (PLUGIN / "skills" / "git-desk" / "SKILL.md").read_text()
        for heading in ("## Rows and requests", "### Say which rows you are on",
                        "### Close the request when you are done"):
            self.assertIn(heading, desk, heading)
        for path in (PLUGIN / "skills" / "pr-loop" / "SKILL.md",
                     PLUGIN / "skills" / "issue-loop" / "SKILL.md",
                     PLUGIN / "refs" / "pr-verification-WHY.md"):
            flat = " ".join(path.read_text().split())
            self.assertIn("git-desk/SKILL.md` → *Rows and requests*", flat, path.name)
            self.assertNotIn("§3", flat, path.name)

    def test_a_batch_runs_in_background_and_comes_back_as_a_digest(self):
        """The user launches a batch and turns away: two interruptions, the
        digest and the outcome, and nothing in between."""
        batch = " ".join((PLUGIN / "refs" / "batch.md").read_text().split())
        for phrase in ("chatdesk.py park", "at most four running at once",
                       "**Pronte**", "**A mano**", "**Niente da fare**",
                       "never inside a code fence", "does **not** interrupt"):
            self.assertIn(phrase, batch, phrase)
        for name in ("pr-loop", "issue-loop"):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("refs/batch.md", text, name)
            self.assertNotIn("1..4", text, name)
        runtime = (PLUGIN / "refs" / "runtime.md").read_text()
        self.assertIn("## Telling the user", runtime)
        self.assertIn("PushNotification", runtime)

    def test_a_heavy_issue_is_read_in_a_sub_chat(self):
        """A WORKFLOW or HARD issue is started in a chat of its own, which
        waits for the go; a desk click falls back to a card."""
        runtime = " ".join((PLUGIN / "refs" / "runtime.md").read_text().split())
        self.assertIn("## Analysis sub-chat", runtime)
        for phrase in ("mcp__ccd_session__start_session", '`initiation: "own_initiative"`',
                       "sub-chat mode"):
            self.assertIn(phrase, runtime, phrase)
        loop = " ".join((PLUGIN / "skills" / "issue-loop" / "SKILL.md").read_text().split())
        self.assertIn("*Analysis sub-chat*", loop)
        self.assertIn("**In sottochat**", loop)
        batch = " ".join((PLUGIN / "refs" / "batch.md").read_text().split())
        self.assertIn("**In sottochat**", batch)
        work = " ".join((PLUGIN / "skills" / "issue-work" / "SKILL.md").read_text().split())
        self.assertIn("**Sub-chat mode**", work)
        self.assertIn("the claim included", work)

    def test_a_loop_runs_in_a_child_session(self):
        """A desk run starts its loop in a child chat that closes the parked
        click under the desk chat's session; an issue needing UI or tests
        gets a per-issue sub-chat."""
        runtime = " ".join((PLUGIN / "refs" / "runtime.md").read_text().split())
        self.assertIn("## Loop sessions", runtime)
        for phrase in ("loop-session mode", "`--session <desk-session-id>`",
                       "notify.py --done run:<flow>", "hands on the UI or on tests"):
            self.assertIn(phrase, runtime, phrase)
        desk = " ".join((PLUGIN / "skills" / "git-desk" / "SKILL.md").read_text().split())
        self.assertIn("*Loop sessions*", desk)
        for name in ("pr-loop", "issue-loop"):
            loop = " ".join((PLUGIN / "skills" / name / "SKILL.md").read_text().split())
            self.assertIn("**In loop-session mode**", loop, name)
        issues = " ".join((PLUGIN / "skills" / "issue-loop" / "SKILL.md").read_text().split())
        self.assertIn("**Hands-on**", issues)

    def test_loops_side_by_side_sign_with_their_own_key_and_claim(self):
        desk = (PLUGIN / "skills" / "git-desk" / "SKILL.md").read_text()
        self.assertIn("### The loop's key", desk)
        rule = (PLUGIN / "skills" / "pr-loop" / "SKILL.md").read_text()
        self.assertIn("### When another loop is open", rule)
        for action in ("list", "take", "release"):
            self.assertIn("claims.py %s" % action, rule)
        for name in ("pr-loop", "issue-loop"):
            loop = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("*When another loop is open*" if name == "issue-loop"
                          else "--loop <loop-key>", loop)
            self.assertIn("--done <loop-key>", loop, name)
            self.assertNotIn("--done run:%s \"" % name, loop)

    def test_the_verification_checklist_keeps_its_cases(self):
        why = (PLUGIN / "refs" / "pr-verification-WHY.md").read_text()
        self.assertIn("claim, not evidence", why)
        for name in ("pr-analyze", "pr-loop"):
            self.assertIn("pr-verification-WHY.md",
                          (PLUGIN / "skills" / name / "SKILL.md").read_text(), name)

    def test_analysis_query_carries_the_decision_context(self):
        query = (PLUGIN / "server" / "gql" / "pr_analysis.graphql").read_text()
        for field in ("author", "bodyText", "reviewThreads",
                      "closingIssuesReferences", "statusCheckRollup"):
            self.assertIn(field, query)
        probe = (PLUGIN / "server" / "gql" / "pr_probe.graphql").read_text()
        for field in ("headRefOid", "reviews", "reviewThreads",
                      "statusCheckRollup"):
            self.assertIn(field, probe)
        # the probe reads review bodies only to say whether one is empty (the
        # provider keeps a bool): no thread or comment text rides on it
        self.assertEqual(probe.count("bodyText"), 1)
        self.assertIn("state bodyText submittedAt", probe)
        self.assertNotIn("comments(", probe)

    def test_desks_stay_attached_unless_the_user_opts_out(self):
        """The desk is the remote, the launching chat is the workplace: every
        click except triage is executed where the user reads it."""
        for name in ("git-desk",):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("attached by\ndefault", text, name)
            self.assertIn("Detached (opt-in)", text, name)
            self.assertIn("chatdesk.py listen", text, name)
            self.assertIn("Monitor(", text, name)
            self.assertNotIn("CLAUDE_PLUGIN_ROOT", text, name)

    def test_the_monitor_expiry_dozes_instead_of_closing_the_desk(self):
        """The Monitor dies at 30 minutes; the desk must not die with it."""
        for name in ("git-desk",):
            text = (PLUGIN / "skills" / name / "SKILL.md").read_text()
            self.assertIn("chatdesk.py doze", text, name)
            self.assertIn("run_in_background", text, name)
            self.assertIn("⏰ sveglia", text, name)
            flat = " ".join(text.split())
            self.assertIn("desk already attached to session", flat, name)
            self.assertIn("never `close`", flat, name)

    def test_the_model_guard_keeps_its_skill_matcher(self):
        """Only the Claude Skill matcher remains after body rewrites were enabled."""
        hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())
        entry, = hooks["hooks"]["PreToolUse"]
        self.assertEqual(entry["matcher"], "Skill")
        self.assertIn("${CLAUDE_PLUGIN_ROOT}/hooks/require-opus-skill.py",
                      entry["hooks"][0]["command"])
        self.assertNotIn("hooks", self.manifest("codex"))
        script = PLUGIN / "hooks" / "require-opus-skill.py"
        self.assertTrue(script.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            def run(skill, model):
                transcript = Path(tmp) / "t.jsonl"
                transcript.write_text(json.dumps(
                    {"message": {"model": model}}) + "\n" if model else "")
                payload = json.dumps({"tool_input": {"skill": skill},
                                      "transcript_path": str(transcript)})
                return subprocess.run([sys.executable, str(script)],
                                      input=payload, capture_output=True,
                                      text=True).returncode
            self.assertEqual(run("git-workflow:pr-loop", "claude-fable-5-1"), 0)
            self.assertEqual(run("git-workflow:pr-loop", "claude-opus-5"), 0)
            self.assertEqual(run("git-workflow:pr-loop", "claude-sonnet-5"), 2)
            self.assertEqual(run("git-workflow:pr-loop", None), 2)
            self.assertEqual(run("git-workflow:pr-analyze", "claude-sonnet-5"), 0)

    def test_body_rewrites_follow_review_history_and_authorship(self):
        self.assertFalse((PLUGIN / "hooks" / "no-pr-body-rewrite.py").exists())
        loop = (PLUGIN / "skills" / "pr-loop" / "SKILL.md").read_text()
        self.assertIn("make existing review comments read as nonsense", loop)
        self.assertIn("Rewriting the description of a PR the user did not author", loop)


if __name__ == "__main__":
    unittest.main(verbosity=2)
