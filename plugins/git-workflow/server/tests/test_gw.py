"""gw CLI tests — stdlib unittest, fixture provider or mocked transports.

    python3 -m unittest tests.test_gw -v      (from server/)

Covers host detection (the one place a wrong default would read as "nothing
to do"), every verb on the fixture, and the two live providers against
recorded REST payloads so the same JSON shape is proven on both services.
"""

import io
import json
import os
import subprocess
import tempfile
import sys
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import gw                          # noqa: E402
import scope                       # noqa: E402
from providers import detect       # noqa: E402
from providers import base         # noqa: E402
from providers import forgejo      # noqa: E402
from providers.forgejo import ForgejoProvider  # noqa: E402
from providers.github import GitHubProvider    # noqa: E402
import verdicts                  # noqa: E402

FIXTURE = str(ROOT / "tests" / "fixtures" / "gw.json")


_NO_KEYCHAIN = mock.patch("providers.forgejo._keychain", return_value="")


def setUpModule():
    _NO_KEYCHAIN.start()


def tearDownModule():
    _NO_KEYCHAIN.stop()


def desk_provider(repo=None):
    """The provider and repo the desk launches on, through its own scope."""
    _, members = scope.build(repos=[repo] if repo else [], get_provider=detect.get_provider)
    return detect.get_provider(members[0]["provider"], members[0]["host"]), members[0]["repo"]


def run(*argv, fixture=FIXTURE):
    out, err = io.StringIO(), io.StringIO()
    env = {"DESK_FIXTURE": fixture} if fixture else {}
    with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err):
        code = gw.main(list(argv))
    return code, out.getvalue(), err.getvalue()


class DetectTest(unittest.TestCase):
    def test_every_remote_form_yields_host_and_repo(self):
        for url in ("ssh://git@hub.genro.com/erpy/erpy-engine.git",
                    "git@hub.genro.com:erpy/erpy-engine.git",
                    "https://hub.genro.com/erpy/erpy-engine",
                    "HTTPS://HUB.GENRO.COM/erpy/erpy-engine.git"):
            self.assertEqual(detect.parse_remote(url), ("hub.genro.com", "erpy/erpy-engine"), url)

    def test_github_is_github_and_forgejo_needs_its_url(self):
        self.assertEqual(detect.provider_for("github.com"), "github")
        with mock.patch.dict(os.environ, {"FORGEJO_URL": "https://hub.genro.com/"}):
            self.assertEqual(detect.provider_for("hub.genro.com"), "forgejo")
        with mock.patch.dict(os.environ, {"FORGEJO_URL": ""}):
            with self.assertRaises(SystemExit) as ctx:
                detect.provider_for("hub.genro.com")
            self.assertIn("FORGEJO_URL=https://hub.genro.com", str(ctx.exception))

    def test_an_unknown_host_is_an_error_not_a_default(self):
        with self.assertRaises(SystemExit):
            detect.provider_for("gitlab.example.org")

    def test_a_host_prefixed_repo_needs_no_origin(self):
        with mock.patch.object(detect, "origin_url", side_effect=AssertionError("origin read")):
            self.assertEqual(detect.resolve("github.com/acme/widgets"), ("github", "acme/widgets", "github.com"))
            self.assertEqual(detect.resolve("acme/widgets", "fixture"), ("fixture", "acme/widgets", None))

    def test_explicit_provider_and_repo_need_no_origin(self):
        with mock.patch.object(detect, "origin_url", side_effect=AssertionError("origin read")):
            code, out, err = run("--provider", "fixture", "--repo", "acme/widgets", "whoami")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"login": "alice"})

    def test_desk_and_cli_preserve_explicit_forgejo_host(self):
        with mock.patch.dict(os.environ, {"FORGEJO_URL": "https://hub.example", "FORGEJO_TOKEN": "t"}), \
             mock.patch.object(detect, "origin_url", side_effect=AssertionError("origin read")), \
             mock.patch.object(ForgejoProvider, "default_branch", return_value="main"):
            p, repo = desk_provider("hub.example/acme/widgets")
            code, out, err = run("--repo", "hub.example/acme/widgets", "repo", "info")
        self.assertEqual((p.base, repo), ("https://hub.example", "acme/widgets"))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["host"], "hub.example")

    def test_the_forgejo_base_keeps_the_scheme_and_port_of_forgejo_url(self):
        with mock.patch.dict(os.environ, {"FORGEJO_URL": "http://localhost:3000", "FORGEJO_TOKEN": "t"}), \
             mock.patch.object(detect, "origin_url", return_value="http://localhost:3000/acme/widgets.git"):
            p, repo = desk_provider()
        self.assertEqual((p.base, repo), ("http://localhost:3000", "acme/widgets"))

    def test_a_new_provider_is_one_class_and_one_registry_entry(self):
        class GitLabProvider(base.Provider):
            name = "gitlab"

            @classmethod
            def hosts(cls):
                return ["gitlab.example"]

        with mock.patch.dict(detect.PROVIDERS, {"gitlab": GitLabProvider}), \
             mock.patch.object(detect, "origin_url", return_value="git@gitlab.example:acme/widgets.git"):
            self.assertEqual(detect.resolve(), ("gitlab", "acme/widgets", "gitlab.example"))
            p, repo = desk_provider()
            self.assertEqual(detect.resolve("acme/widgets", "gitlab"), ("gitlab", "acme/widgets", "gitlab.example"))
        self.assertEqual((type(p), p.host, repo), (GitLabProvider, "gitlab.example", "acme/widgets"))

    def test_a_bare_repo_without_origin_names_what_is_missing(self):
        with self.assertRaises(SystemExit) as ctx:
            detect.resolve("acme/widgets", None, cwd="/")
        self.assertIn("host in --repo", str(ctx.exception))
        self.assertNotIn("no --repo given", str(ctx.exception))

    def test_the_cli_exits_2_on_an_unknown_host(self):
        with mock.patch.object(detect, "origin_url", return_value="https://gitlab.example.org/a/b.git"):
            code, out, err = run("whoami")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("unknown git host", err)

    def test_the_desk_no_longer_defaults_to_github(self):
        with mock.patch.object(detect, "origin_url", return_value="ssh://git@hub.genro.com/erpy/x.git"), \
             mock.patch.dict(os.environ, {"FORGEJO_URL": ""}):
            with self.assertRaises(SystemExit):
                desk_provider()


class FixtureVerbsTest(unittest.TestCase):
    R = ("--provider", "fixture", "--repo", "acme/widgets")

    def verb(self, *argv):
        code, out, err = run(*self.R, *argv)
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_whoami_and_repo(self):
        self.assertEqual(self.verb("whoami"), {"login": "alice"})
        self.assertEqual(self.verb("repo", "default-branch"), {"default_branch": "main"})
        info = self.verb("repo", "info")
        self.assertEqual((info["repo"], info["provider"], info["default_branch"]),
                         ("acme/widgets", "fixture", "main"))

    def test_pr_list_and_mine(self):
        self.assertEqual([r["n"] for r in self.verb("pr", "list")], [7, 8])
        self.assertEqual([r["n"] for r in self.verb("pr", "list", "--mine")], [7])
        self.assertEqual([r["n"] for r in self.verb("pr", "list", "--state", "all")], [7, 8])
        self.assertEqual(self.verb("pr", "list", "--state", "closed"), [])

    def test_writes_create_apply_and_read_back(self):
        made = self.verb("issue", "create", "--title", "Need gw", "--body", "please",
                         "--label", "bug", "--assignee", "@me")
        self.assertEqual(made["n"], 4)
        self.assertTrue(made["url"].endswith("/issues/4"))
        self.assertEqual(self.verb("label", "ensure", "needs-verification"), {"label": "needs-verification"})
        pr = self.verb("pr", "create", "--title", "Fix", "--body", "Fixes #3", "--head", "fix/3",
                       "--label", "needs-verification", "--assignee", "@me", "--reviewer", "bob")
        self.assertEqual((pr["n"], pr["base"], pr["draft"]), (9, "main", False))
        self.assertEqual([c["issue"] for c in pr["closes"]], [3])
        self.assertEqual(pr["req"], ["bob"])
        self.assertEqual(self.verb("pr", "comment", "7", "--body", "on it")["url"].split("#")[0],
                         "https://example.test/acme/widgets/issues/7")
        self.assertEqual(self.verb("collaborators"), ["alice", "bob", "carol"])

    def test_verified_drops_the_label_and_records_the_tested_sha(self):
        import deskstate
        with tempfile.TemporaryDirectory() as state_dir:
            with mock.patch.object(deskstate, "STATE_DIR", Path(state_dir)):
                done = self.verb("pr", "verified", "7", "--sha", "h7")
                note = deskstate.load("acme/widgets")["prs"]["7"]
        self.assertEqual(done["verified_sha"], "h7")
        self.assertEqual(note["verified_sha"], "h7")
        self.assertTrue(note["verified_at"])

    def test_a_reviewer_outside_the_repo_is_refused_before_anything_is_created(self):
        code, out, err = run(*self.R, "pr", "create", "--title", "t", "--body", "b", "--head", "h",
                             "--reviewer", "nobody")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not collaborators", err)

    def test_an_unlinked_fixes_fails_after_printing_the_pr(self):
        code, out, err = run(*self.R, "pr", "create", "--title", "t", "--body", "Fixes #404", "--head", "h")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["closes"], [])
        self.assertIn("#404", err)

    def test_partial_creation_keeps_the_item_identity(self):
        for kind, stages in (("pr", ("add_assignees", "add_labels", "add_reviewers", "pr_detail")),
                             ("issue", ("add_assignees", "add_labels"))):
            for stage in stages:
                with self.subTest(kind=kind, stage=stage):
                    argv = [*self.R, kind, "create", "--title", "t", "--body", "b",
                            "--assignee", "alice", "--label", "bug"]
                    if kind == "pr":
                        argv += ["--head", "fix", "--reviewer", "bob"]
                    with mock.patch("providers.fixture.FixtureProvider." + stage,
                                    side_effect=RuntimeError("service unavailable")):
                        code, out, err = run(*argv)
                    made = json.loads(out)
                    self.assertEqual(code, 1)
                    self.assertEqual(made["status"], "partial")
                    self.assertEqual(made["n"], 9 if kind == "pr" else 4)
                    self.assertTrue(made["url"].endswith("/" + str(made["n"])))
                    self.assertIn(made["url"], err)
                    self.assertIn("instead of creating it again", err)

    def test_each_issue_named_in_the_body_must_be_linked(self):
        code, out, err = run(*self.R, "pr", "create", "--title", "t",
                             "--body", "Fixes #3. Fixes #404", "--head", "fix")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "partial")
        self.assertEqual([c["issue"] for c in json.loads(out)["closes"]], [3])
        self.assertIn("#404", err)
        self.assertNotIn("#3", err)

    def test_all_linked_issues_succeed_even_when_repeated(self):
        made = self.verb("pr", "create", "--title", "t", "--head", "fix",
                         "--body", "Fixes #3. Resolves #3")
        self.assertEqual([c["issue"] for c in made["closes"]], [3])
        self.assertNotIn("status", made)

    def test_there_is_no_verb_that_rewrites_a_pr_body(self):
        with redirect_stderr(io.StringIO()) as err, self.assertRaises(SystemExit) as ctx:
            gw.main([*self.R, "pr", "edit", "7", "--body", "x"])
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("unrecognized arguments: --body", err.getvalue())

    def test_pr_view_carries_the_documented_shape(self):
        pr = self.verb("pr", "view", "7")
        for key in ("n", "title", "body", "state", "draft", "author", "assignees", "labels",
                    "created", "updated", "base", "head", "merge", "decision", "req",
                    "reviews", "closes", "comments", "url"):
            self.assertIn(key, pr)
        self.assertEqual(pr["head"], {"ref": "fix/7-widget", "sha": "h7"})
        self.assertEqual(pr["closes"], [{"issue": 3, "source": "provider"}])
        self.assertEqual(self.verb("pr", "reviews", "7")[0]["commit"], "h7")

    def test_pr_diff_text_and_names(self):
        code, out, _ = run(*self.R, "pr", "diff", "7")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("diff --git a/widgets/core.py"))
        self.assertEqual(self.verb("pr", "diff", "7", "--name-only"), ["widgets/core.py", "CHANGELOG.md"])

    def test_issue_list_and_view(self):
        self.assertEqual([i["n"] for i in self.verb("issue", "list")], [3])
        issue = self.verb("issue", "view", "3")
        self.assertEqual(issue["comments"][0]["who"], "alice")

    def test_incomplete_issue_list_fails_without_partial_output(self):
        with mock.patch("providers.fixture.FixtureProvider.issues", return_value={"rows": [], "truncated": True}):
            code, out, err = run(*self.R, "issue", "list")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("incomplete", err)

    def test_api_expands_repo_and_returns_the_recorded_body(self):
        self.assertEqual(self.verb("api", "repos/{repo}/branches/main/protection"),
                         {"enforce_admins": {"enabled": True}})

    def test_raw_field_is_json_where_a_plain_field_is_a_string(self):
        """A form field typed as a bool rejects the string "true" with a 422,
        which is what left `gw pr merge`'s own call impossible to compose."""
        with mock.patch("providers.fixture.FixtureProvider.api", return_value=None) as api:
            self.verb("api", "repos/{repo}/pulls/7/merge", "-X", "POST",
                      "-f", "Do=merge", "-F", "delete_branch_after_merge=true")
        self.assertEqual(api.call_args.kwargs["fields"],
                         {"Do": "merge", "delete_branch_after_merge": True})

    def test_a_raw_field_that_is_not_json_is_refused_by_name(self):
        code, out, err = run(*self.R, "api", "repos/{repo}/x", "-F", "flag=yes")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("not JSON", err)

    def test_merge_reports_the_state_of_every_issue_the_pr_closed(self):
        merged = self.verb("pr", "merge", "7", "--delete-branch")
        self.assertEqual((merged["n"], merged["state"], merged["merge"]),
                         (7, "merged", "MERGED"))
        self.assertEqual(merged["closes"],
                         [{"issue": 3, "source": "provider", "state": "closed"}])

    def test_review_is_of_the_head_the_user_read(self):
        with mock.patch("providers.fixture.FixtureProvider.review",
                        return_value={"url": "u"}) as review:
            made = self.verb("pr", "review", "8", "--approve", "--commit", "h8")
            self.assertEqual(made, {"n": 8, "event": "approve", "commit": "h8", "url": "u"})
            self.assertEqual(review.call_args.args[1:], (8, "approve", "", "h8"))
            self.verb("pr", "review", "8", "--request-changes", "--commit", "h8",
                      "--body", "Please split it.")
            self.assertEqual(review.call_args.args[1:],
                             (8, "changes", "Please split it.", "h8"))

    def test_review_refusals_post_nothing(self):
        for argv, why in (
                (("8", "--approve", "--commit", "h0"), "moved"),
                (("7", "--approve", "--commit", "h7"), "yours"),
                (("8", "--request-changes", "--commit", "h8"), "motivation"),
                (("8", "--request-changes", "--commit", "h8", "--body",
                  "Split it.\n\nGenerated with Claude Code"), "which tool"),
        ):
            with self.subTest(argv=argv), mock.patch(
                    "providers.fixture.FixtureProvider.review") as review:
                code, out, err = run(*self.R, "pr", "review", *argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)
                review.assert_not_called()

    def test_an_issue_closes_with_the_comment_that_says_what_fixed_it(self):
        with mock.patch("providers.fixture.FixtureProvider.issue_close",
                        return_value={"url": "u"}) as close:
            made = self.verb("issue", "close", "3", "--body", "Fixed by #7.")
        self.assertEqual(made, {"n": 3, "state": "closed", "url": "u"})
        self.assertEqual(close.call_args.args[1:], (3, "Fixed by #7."))
        for argv, why in ((("--body", " "), "comment"),
                          (("--body", "Fixed. Generated with a tool"), "which tool")):
            with self.subTest(argv=argv), mock.patch(
                    "providers.fixture.FixtureProvider.issue_close") as close:
                code, out, err = run(*self.R, "issue", "close", "3", *argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)
                close.assert_not_called()

    def test_a_label_comes_off_the_way_it_goes_on(self):
        for kind, n in (("issue", "3"), ("pr", "7")):
            with self.subTest(kind=kind), \
                    mock.patch("providers.fixture.FixtureProvider.add_labels") as add, \
                    mock.patch("providers.fixture.FixtureProvider.remove_label") as remove:
                self.verb(kind, "edit", n, "--add-label", "enhancement",
                          "--remove-label", "bug", "--remove-label", "stale")
                self.assertEqual(add.call_args.args[1:], (int(n), ["enhancement"]))
                self.assertEqual([c.args[1:] for c in remove.call_args_list],
                                 [(int(n), "bug"), (int(n), "stale")])

    def test_a_pr_closes_with_its_reason_and_only_when_it_is_the_users_call(self):
        with mock.patch("providers.fixture.FixtureProvider.pr_close",
                        return_value={"url": "u"}) as close:
            made = self.verb("pr", "close", "7", "--body", "Superseded by #9.")
            self.assertEqual(made, {"n": 7, "state": "closed", "url": "u"})
            self.assertEqual(close.call_args.args[1:], (7, "Superseded by #9."))
            self.verb("pr", "close", "8", "--body", "Agreed with carol.", "--theirs")
            self.assertEqual(close.call_count, 2)
        for argv, why in ((("7", "--body", " "), "comment"),
                          (("7", "--body", "Stale. Generated with a tool"), "which tool"),
                          (("8", "--body", "Stale."), "carol's")):
            with self.subTest(argv=argv), mock.patch(
                    "providers.fixture.FixtureProvider.pr_close") as close:
                code, out, err = run(*self.R, "pr", "close", *argv)
                self.assertEqual((code, out), (1, ""))
                self.assertIn(why, err)
                close.assert_not_called()
        with mock.patch("providers.fixture.FixtureProvider.pr_detail",
                        return_value={"state": "merged", "author": "alice"}):
            code, out, err = run(*self.R, "pr", "close", "7", "--body", "Stale.")
        self.assertEqual(code, 1)
        self.assertIn("nothing to close", err)

    def test_cleanup_reads_both_sides_and_the_labels(self):
        links = {"open": [], "merged": [{"n": 5, "base": "main", "closes": [{"issue": 3}]}]}
        with mock.patch("providers.fixture.FixtureProvider.pull_links", return_value=links), \
                mock.patch("providers.fixture.FixtureProvider.labels",
                           return_value=[{"name": "bug", "description": "a defect"}]):
            self.assertEqual(self.verb("label", "list"), [{"name": "bug", "description": "a defect"}])
            got = self.verb("cleanup")
            only = self.verb("cleanup", "--pulls", "7")
        self.assertEqual((got["default"], got["me"], got["clone"]), ("main", "alice", False))
        self.assertEqual([(i["n"], i["state"], i["open_prs"]) for i in got["issues"]],
                         [(3, "fixed", [7])])
        self.assertEqual([(p["n"], p["mine"], p["state"]) for p in got["pulls"]],
                         [(7, True, "open"), (8, False, "open")])
        self.assertEqual(got["labels"], [{"name": "bug", "description": "a defect",
                                          "issues": 1, "pulls": 1}])
        self.assertEqual((only["issues"], [p["n"] for p in only["pulls"]]), ([], [7]))

    def milestone_fixture(self, state_dir):
        data = json.loads(Path(FIXTURE).read_text())
        data["milestones"] = [
            {"id": 2, "title": "Later", "description": "", "state": "open",
             "open": 0, "closed": 0, "due": None},
            {"id": 1, "title": "Next release", "description": "", "state": "open",
             "open": 2, "closed": 0, "due": "2026-12-20"},
            {"id": 3, "title": "release_0112261000", "description": "", "state": "closed",
             "open": 0, "closed": 4, "due": None}]
        data["issues"][0]["milestone"] = "Next release"
        data["rows"][0]["milestone"] = "Next release"
        path = Path(state_dir) / "gw.json"
        path.write_text(json.dumps(data))
        return str(path)

    def test_a_milestone_is_read_by_title_with_its_open_issues_and_prs(self):
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.milestone_fixture(tmp)

            def verb(*argv):
                code, out, err = run(*self.R, *argv, fixture=fixture)
                self.assertEqual(code, 0, err)
                return json.loads(out)
            self.assertEqual([m["title"] for m in verb("milestone", "list")],
                             ["Next release", "Later"])
            self.assertEqual(len(verb("milestone", "list", "--state", "all")), 3)
            got = verb("milestone", "view", "Next release")
            self.assertEqual((got["id"], got["issues"]), (1, [{"n": 3, "title": "Widget breaks"}]))
            self.assertEqual([(p["n"], p["base"], p["draft"]) for p in got["pulls"]],
                             [(7, "main", False)])
            self.assertEqual(verb("milestone", "ensure", "Later")["created"], False)
            made = verb("milestone", "ensure", "After that", "--description", "d")
            self.assertEqual((made["created"], made["id"]), (True, 4))
            for argv, why in ((("milestone", "view", "release_0112261000"), "no open milestone"),
                              (("issue", "edit", "3", "--milestone", "Nope"), "no open milestone"),
                              (("milestone", "close", "Next release"), "#3, #7")):
                code, out, err = run(*self.R, *argv, fixture=fixture)
                self.assertEqual((code, out), (1, ""), argv)
                self.assertIn(why, err)
            closed = verb("milestone", "close", "Later", "--rename", "release_1112261200")
            self.assertEqual((closed["title"], closed["state"], closed["carried"]),
                             ("release_1112261200", "closed", None))
            code, out, err = run(*self.R, "milestone", "close", "Next release", "--carry",
                                 fixture=fixture)
            self.assertEqual(code, 1)
            self.assertIn("--carry needs --rename", err)

    def test_closing_with_carry_keeps_what_did_not_ship_under_the_old_title(self):
        """One process, so the writes are seen by the reads that follow."""
        with tempfile.TemporaryDirectory() as tmp:
            fixture = self.milestone_fixture(tmp)
            with mock.patch.dict(os.environ, {"DESK_FIXTURE": fixture}):
                p = detect.get_provider("fixture", None)
            out = io.StringIO()
            args = gw.build_parser().parse_args(
                [*self.R, "milestone", "close", "Next release",
                 "--rename", "release_1112261200", "--carry"])
            with redirect_stdout(out):
                args.run(p, "acme/widgets", args)
            closed = json.loads(out.getvalue())
            self.assertEqual((closed["id"], closed["title"], closed["state"]),
                             (1, "release_1112261200", "closed"))
            self.assertEqual(closed["carried"]["items"], [3, 7])
            fresh = closed["carried"]["milestone"]
            self.assertEqual((fresh["title"], fresh["state"]), ("Next release", "open"))
            self.assertEqual([m["title"] for m in p.milestones("acme/widgets")],
                             ["Later", "Next release"])
            self.assertEqual(p.milestone_items("acme/widgets", fresh),
                             {"issues": [{"n": 3, "title": "Widget breaks"}],
                              "pulls": [{"n": 7, "title": "Fix the widget"}]})

    def test_an_item_enters_a_milestone_by_its_title(self):
        open_ones = [{"id": 5, "title": "Next release"}]
        for argv, n in ((("issue", "edit", "3"), 3), (("pr", "edit", "7"), 7),
                        (("pr", "create", "--title", "t", "--body", "b", "--head", "h"), 9)):
            with self.subTest(argv=argv), \
                    mock.patch("providers.fixture.FixtureProvider.milestones",
                               return_value=open_ones), \
                    mock.patch("providers.fixture.FixtureProvider.set_milestone") as put:
                self.verb(*argv, "--milestone", "Next release")
                self.assertEqual(put.call_args.args[1:], (n, 5))

    def opened(self, *extra, head="feat/x", train=True, milestones=("Next release",), land=True):
        """What `pr create` answers, and the PR as the service then holds it."""
        data = json.loads(Path(FIXTURE).read_text())
        data["files_at"] = {"main:CLAUDE.md": "# Rules\n%s\n" % ("release-train: yes" if train else "")}
        data["milestones"] = [{"id": i, "title": title, "state": "open", "due": None}
                              for i, title in enumerate(milestones, 1)]
        data["gates"]["main"]["can_land"] = land
        made = []

        def provider(*args, **kw):
            made.append(get_provider(*args, **kw))
            return made[-1]

        get_provider = gw.get_provider
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(gw, "get_provider", provider):
            path = Path(tmp, "gw.json")
            path.write_text(json.dumps(data))
            code, out, err = run(*self.R, "pr", "create", "--title", "t", "--body", "b",
                                 "--head", head, *extra, fixture=str(path))
        kept = made[0].data
        row = next((r for r in kept["rows"] if r["n"] == 9), None)
        return code, json.loads(out) if out else None, err, row, kept.get("comments") or []

    def test_on_a_release_train_a_pr_opens_inside_the_next_release(self):
        code, made, err, row, _ = self.opened()
        self.assertEqual((code, made["release"], row["milestone"]), (0, "Next release", "Next release"), err)
        _, made, _, row, _ = self.opened("--label", "needs-verification", milestones=())
        self.assertEqual((made["release"], row["labels"]), ("release", ["needs-verification", "release"]))

    def test_a_pr_enters_no_release_by_itself_when_it_should_not(self):
        for name, extra, kw in (("no train", (), {"train": False}),
                                ("the author may not merge", (), {"land": False}),
                                ("nobody says who may", (), {"land": None}),
                                ("another base", ("--base", "live"), {}),
                                ("the release PR", (), {"head": "release_2912261101"})):
            with self.subTest(name):
                code, made, err, row, _ = self.opened(*extra, **kw)
                self.assertEqual((code, made["release"], row.get("milestone"), row["labels"]),
                                 (0, None, None, []), err)

    def test_a_held_pr_says_why_and_several_milestones_are_not_guessed(self):
        _, made, _, row, comments = self.opened("--hold", "waits for the customer")
        self.assertEqual((made["release"], row.get("milestone")), (None, None))
        self.assertEqual([c["body"] for c in comments],
                         ["Kept out of the next release: waits for the customer"])
        code, made, err, row, _ = self.opened(milestones=("One", "Two"))
        self.assertEqual((code, made, row), (1, None, None))
        self.assertIn("'One', 'Two'", err)
        self.assertEqual(self.opened("--milestone", "Two", milestones=("One", "Two"))[1]["release"], "Two")

    def test_a_service_that_fails_is_not_a_repository_without_a_train(self):
        with mock.patch("providers.fixture.FixtureProvider.file_at",
                        side_effect=RuntimeError("HTTP 502")):
            code, out, err = run(*self.R, "pr", "create", "--title", "t", "--body", "b", "--head", "h")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("502", err)

    def test_squash_is_the_callers_reading_and_reaches_the_provider(self):
        with mock.patch("providers.fixture.FixtureProvider.merge") as merge:
            merge.return_value = {"state": "merged", "merge": "MERGED", "closes": []}
            self.verb("pr", "merge", "7", "--squash", "--delete-branch")
            self.assertEqual(merge.call_args.kwargs,
                             {"method": "squash", "delete_branch": True})
            merge.reset_mock()
            self.verb("pr", "merge", "7")
            self.assertEqual(merge.call_args.kwargs,
                             {"method": "merge", "delete_branch": False})

    def test_the_merge_command_handed_to_the_user_carries_no_token(self):
        """It used to be a curl with $FORGEJO_TOKEN in it: a command nobody
        could paste without leaking the token the keychain exists to hold."""
        command = base.Provider().merge_command("acme/widgets", 7)
        self.assertEqual(command, "gw pr merge 7 --repo acme/widgets --delete-branch")

    def test_the_repo_goes_before_or_after_the_verb(self):
        """merge_command hands the user `gw pr merge 7 --repo ...`: argparse
        refused it, --repo being an option of `gw` alone."""
        for argv in (("--repo", "acme/widgets", "pr", "view", "7"),
                     ("pr", "view", "7", "--repo", "acme/widgets"),
                     ("repo", "info", "-R", "acme/widgets")):
            with mock.patch.object(detect, "origin_url", side_effect=AssertionError("origin read")):
                code, _, err = run("--provider", "fixture", *argv)
            self.assertEqual(code, 0, err)
        words = base.Provider().merge_command("acme/widgets", 7).split()[1:]
        self.assertEqual(gw.build_parser().parse_args(words).repo, "acme/widgets")

    def test_the_reads_an_analysis_needs_have_a_verb_each(self):
        self.assertEqual(self.verb("pr", "probe", "7")["head"], "h7")
        self.assertEqual(self.verb("pr", "snapshot", "7")["n"], 7)
        threads = self.verb("pr", "threads", "7")
        self.assertEqual(threads["threads"][0]["comments"][0]["id"], 71)
        self.assertEqual(threads["incomplete"], ["thread comments"])
        self.assertEqual(self.verb("pr", "files", "7")[0]["path"], "widgets/core.py")
        self.assertEqual(self.verb("pr", "requests", "8")[0]["who"], "alice")
        self.assertEqual(self.verb("repo", "compare", "a", "h7")["incomplete"], False)
        self.assertEqual(run(*self.R, "repo", "file", "widgets/core.py", "--ref", "h7")[1], "y\n")
        self.assertEqual(self.verb("repo", "gate")["main"]["can_land"], True)
        self.assertEqual(self.verb("pr", "list", "--reviewed-by", "@me")[0]["n"], 8)

    def test_a_service_without_a_read_says_so(self):
        with mock.patch("providers.fixture.FixtureProvider.analysis_probe", return_value=None):
            code, out, err = run(*self.R, "pr", "probe", "7")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("gw pr snapshot", err)
        with mock.patch("providers.fixture.FixtureProvider.compare", base.Provider.compare):
            code, out, err = run(*self.R, "repo", "compare", "a", "b")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("git diff", err)

    def test_the_queue_carries_the_merge_state_of_the_users_own_prs(self):
        bare = {"rows": [{"n": 7, "merge": None}, {"n": 8, "merge": None}], "total": 2, "truncated": False}
        with mock.patch("providers.fixture.FixtureProvider.queue", return_value=bare):
            queue = self.verb("pr", "queue")
        self.assertEqual((queue["me"], [r["merge"] for r in queue["rows"]]), ("alice", ["CLEAN", "UNKNOWN"]))

    def test_unseen_issues_are_the_ones_never_commented_on(self):
        seen = "providers.fixture.FixtureProvider.issue_relations"
        self.assertEqual([i["n"] for i in self.verb("issue", "list", "--unseen")], [3])
        with mock.patch(seen, return_value={"commented": [3], "assigned": [], "complete": True}):
            self.assertEqual(self.verb("issue", "list", "--unseen"), [])
        with mock.patch(seen, return_value={"commented": [], "assigned": [], "complete": False}):
            self.assertEqual(run(*self.R, "issue", "list", "--unseen")[:2], (1, ""))

    def test_answering_a_thread_editing_a_comment_dropping_a_reviewer(self):
        with mock.patch.dict(os.environ, {"DESK_FIXTURE": FIXTURE}):
            p = detect.get_provider("fixture")
        with mock.patch.object(gw, "get_provider", return_value=p):
            self.assertEqual(run(*self.R, "pr", "comment", "7", "--body", "x", "--edit-last")[0], 1)
            for argv in (("comment", "7", "--body", "one"), ("comment", "7", "--body", "two", "--edit-last"),
                         ("reply", "7", "71", "--body", "Because."), ("edit", "8", "--remove-reviewer", "@me")):
                code, _, err = run(*self.R, "pr", *argv)
                self.assertEqual(code, 0, err)
        self.assertEqual([c["body"] for c in p.data["comments"]], ["two"])
        self.assertEqual(p.data["replies"], [{"n": 7, "to": 71, "body": "Because."}])
        self.assertEqual(p.pr_detail("acme/widgets", 8)["req"], [])

    def test_a_missing_item_exits_1_with_a_message(self):
        code, out, err = run(*self.R, "pr", "view", "99")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no PR 99", err)


# ---- recorded payloads, the shape both REST APIs share -------------------

def _user(login):
    return {"login": login, "id": 1}


PULL = {
    "number": 12, "title": "Add gw", "body": "Adds it.\n\nFixes #4",
    "state": "open", "draft": False, "merged": False, "mergeable": True,
    "mergeable_state": "blocked", "user": _user("alice"),
    "assignees": [_user("alice")], "labels": [{"name": "needs-verification"}],
    "requested_reviewers": [_user("bob")],
    "base": {"ref": "main", "sha": "b" * 40}, "head": {"ref": "codex/gw", "sha": "h" * 40},
    "created_at": "2026-09-08T10:00:00Z", "updated_at": "2026-09-08T11:00:00Z",
    "comments": 2, "review_comments": 1, "html_url": "https://x/acme/widgets/pull/12",
}
REVIEWS_GH = [
    {"user": _user("bob"), "state": "CHANGES_REQUESTED", "commit_id": "0" * 40,
     "submitted_at": "2026-09-08T10:30:00Z", "body": "no"},
    {"user": _user("bob"), "state": "APPROVED", "commit_id": "h" * 40,
     "submitted_at": "2026-09-08T10:45:00Z", "body": ""},
    {"user": _user("bob"), "state": "PENDING", "commit_id": "h" * 40, "submitted_at": None, "body": ""},
]
REVIEWS_FJ = [dict(r, state={"CHANGES_REQUESTED": "REQUEST_CHANGES"}.get(r["state"], r["state"]))
              for r in REVIEWS_GH]
ISSUE = {"number": 4, "title": "Need gw", "body": "please", "state": "open",
         "user": _user("dave"), "assignees": [], "labels": [{"name": "enhancement"}],
         "created_at": "2026-09-01T00:00:00Z", "updated_at": "2026-09-02T00:00:00Z",
         "html_url": "https://x/acme/widgets/issues/4"}
COMMENTS = [{"user": _user("alice"), "created_at": "2026-09-02T00:00:00Z", "body": "on it"}]
DIFF = "diff --git a/server/gw.py b/server/gw.py\n--- a/server/gw.py\n+++ b/server/gw.py\n@@ -0,0 +1 @@\n+x\n"

EXPECTED = {
    "n": 12, "title": "Add gw", "body": "Adds it.\n\nFixes #4", "state": "open",
    "draft": False, "author": "alice", "assignees": ["alice"], "labels": ["needs-verification"],
    "created": "2026-09-08", "updated": "2026-09-08T11:00:00Z",
    "base": {"ref": "main", "sha": "b" * 40}, "head": {"ref": "codex/gw", "sha": "h" * 40},
    "decision": "APPROVED", "req": ["bob"],
    "reviews": [
        {"who": "bob", "state": "CHANGES_REQUESTED", "on": "2026-09-08", "commit": "0" * 40, "has_text": True},
        {"who": "bob", "state": "APPROVED", "on": "2026-09-08", "commit": "h" * 40, "has_text": False},
    ],
    "comments": 3, "url": "https://x/acme/widgets/pull/12", "milestone": None, "merge_commit": None,
}


class GitHubShapeTest(unittest.TestCase):
    def gh(self, *args, **kw):
        joined = " ".join(args)
        if joined.startswith("api graphql"):
            return json.dumps([{"data": {"repository": {"pullRequest": {
                "closingIssuesReferences": {"nodes": [{"number": 4}]}}}}}])
        table = {
            "api repos/acme/widgets/pulls/12": PULL,
            "api repos/acme/widgets/pulls/12/reviews?per_page=100": REVIEWS_GH,
            "api repos/acme/widgets/pulls?state=open&per_page=100&sort=created&direction=desc": [PULL],
            "api repos/acme/widgets/issues/4": ISSUE,
            "api repos/acme/widgets/issues/4/comments?per_page=100": COMMENTS,
        }
        if joined == "pr diff 12 --repo acme/widgets":
            return DIFF
        data = table[" ".join(args[:2])]
        return json.dumps([data] if "--paginate" in args else data)

    def test_lists_and_reviews_include_later_pages(self):
        def gh(*args):
            if args[1].endswith("/12"):
                return json.dumps(PULL)
            if args[1] == "graphql":
                return self.gh(*args)
            self.assertIn("--paginate", args)
            self.assertIn("--slurp", args)
            if "/reviews?" in args[1]:
                return json.dumps([[REVIEWS_GH[0]], [REVIEWS_GH[1]]])
            return json.dumps([[dict(PULL, user=_user("other"))], [PULL]])

        with mock.patch("providers.github._gh", side_effect=gh), \
             mock.patch.object(GitHubProvider, "whoami", return_value="alice"):
            pr = GitHubProvider().pr_detail("acme/widgets", 12)
            code, out, err = run("--repo", "github.com/acme/widgets", "pr", "list", "--mine")
        self.assertEqual(pr["decision"], "APPROVED")
        self.assertEqual(len(pr["reviews"]), 2)
        self.assertEqual(code, 0, err)
        self.assertEqual([row["author"] for row in json.loads(out)], ["alice"])

    def test_a_review_names_the_commit_and_the_event(self):
        calls = []

        def gh(*args, **kw):
            calls.append((args, json.loads(kw.get("stdin") or "null")))
            return json.dumps({"html_url": "https://x/pull/12#review"})
        with mock.patch("providers.github._gh", side_effect=gh):
            made = GitHubProvider().review("acme/widgets", 12, "changes", "Split it.", "abc")
        args, body = calls[0]
        self.assertEqual(args[:4], ("api", "repos/acme/widgets/pulls/12/reviews", "-X", "POST"))
        self.assertEqual(body, {"event": "REQUEST_CHANGES", "commit_id": "abc",
                                "body": "Split it."})
        self.assertEqual(made, {"url": "https://x/pull/12#review"})

    def test_a_pr_close_and_the_label_list_speak_github(self):
        calls = []

        def gh(*args, **kw):
            calls.append((args, kw.get("stdin")))
            if "/labels?" in args[1]:
                return json.dumps([[{"name": "bug", "description": None}]])
            return json.dumps({"html_url": "https://x/pull/12#c"})

        with mock.patch("providers.github._gh", side_effect=gh):
            made = GitHubProvider().pr_close("acme/widgets", 12, "Superseded by #14.")
            labels = GitHubProvider().labels("acme/widgets")
        self.assertEqual(made, {"url": "https://x/pull/12#c"})
        self.assertEqual(calls[1][0][:4], ("api", "repos/acme/widgets/pulls/12", "-X", "PATCH"))
        self.assertEqual(json.loads(calls[1][1]), {"state": "closed"})
        self.assertEqual(labels, [{"name": "bug", "description": ""}])

    def test_milestones_speak_github_by_number(self):
        calls = []
        one = {"id": 99001, "number": 3, "title": "Next release", "state": "open",
               "open_issues": 2, "closed_issues": 0, "due_on": None}

        def gh(*args, **kw):
            calls.append((args, kw.get("stdin")))
            if "/milestones?" in args[1]:
                return json.dumps([[one]])
            if "/issues?" in args[1]:
                return json.dumps([[ISSUE, dict(ISSUE, number=12, pull_request={})]])
            return json.dumps(dict(one, state="closed"))

        with mock.patch("providers.github._gh", side_effect=gh):
            p = GitHubProvider()
            rows = p.milestones("acme/widgets")
            items = p.milestone_items("acme/widgets", rows[0])
            p.set_milestone("acme/widgets", 4, rows[0]["id"])
            p.set_milestone("acme/widgets", 4, None)
            closed = p.milestone_update("acme/widgets", rows[0]["id"], state="closed")
        self.assertEqual((rows[0]["id"], rows[0]["due"]), (3, None))
        self.assertIn("milestone=3&state=open", calls[1][0][1])
        self.assertEqual(([i["n"] for i in items["issues"]], [i["n"] for i in items["pulls"]]),
                         ([4], [12]))
        self.assertEqual([json.loads(c[1]) for c in calls[2:]],
                         [{"milestone": 3}, {"milestone": None}, {"state": "closed"}])
        self.assertEqual(calls[4][0][1], "repos/acme/widgets/milestones/3")
        self.assertEqual(closed["state"], "closed")

    def test_issue_comments_include_later_pages(self):
        def gh(*args):
            if "/comments?" in args[1]:
                self.assertIn("--paginate", args)
                self.assertIn("--slurp", args)
                return json.dumps([COMMENTS, [dict(COMMENTS[0], body="later")]])
            return json.dumps(ISSUE)

        with mock.patch("providers.github._gh", side_effect=gh):
            issue = GitHubProvider().issue_detail("acme/widgets", 4)
        self.assertEqual([c["body"] for c in issue["comments"]], ["on it", "later"])

    def test_linked_issues_include_later_pages(self):
        pages = [{"data": {"repository": {"pullRequest": {
            "closingIssuesReferences": {"nodes": [{"number": n}]}}}}} for n in (4, 5)]
        with mock.patch("providers.github._gh", return_value=json.dumps(pages)) as gh:
            closes = GitHubProvider()._closes("acme/widgets", 12)
        self.assertEqual([c["issue"] for c in closes], [4, 5])
        self.assertIn("--paginate", gh.call_args.args)
        self.assertIn("--slurp", gh.call_args.args)
        self.assertIn("after:$endCursor", GitHubProvider.CLOSES_GQL)
        self.assertIn("pageInfo{hasNextPage endCursor}", GitHubProvider.CLOSES_GQL)

    def test_get_fields_never_switch_to_post(self):
        with mock.patch("providers.github._gh", return_value="[]") as gh:
            GitHubProvider().api("repos/acme/widgets/issues", method="GET", fields={"state": "open"})
        gh.assert_called_once_with("api", "repos/acme/widgets/issues", "-X", "GET", "-f", "state=open")

    def test_writes_go_through_gh_api_with_a_json_body(self):
        calls = []

        def gh(*args, stdin=None):
            calls.append((args, json.loads(stdin) if stdin else None))
            if args[1] == "repos/acme/widgets/labels/needs-verification":
                raise RuntimeError("gh api failed: Not Found (HTTP 404)")
            return json.dumps({"number": 13, "html_url": "https://x/acme/widgets/pull/13"})

        with mock.patch("providers.github._gh", side_effect=gh):
            p = GitHubProvider()
            self.assertEqual(p.pr_create("acme/widgets", "t", "b", "fix/3", "main", draft=True)["n"], 13)
            p.add_reviewers("acme/widgets", 13, ["bob"])
            p.add_labels("acme/widgets", 13, ["needs-verification"])
            p.add_assignees("acme/widgets", 13, ["alice"], pull=True)
            p.label_ensure("acme/widgets", "needs-verification", "5319E7", "d")
            self.assertEqual(p.comment("acme/widgets", 13, "hi")["url"], "https://x/acme/widgets/pull/13")
        self.assertEqual(calls[0], (("api", "repos/acme/widgets/pulls", "-X", "POST", "--input", "-"),
                                    {"title": "t", "body": "b", "head": "fix/3", "base": "main", "draft": True}))
        self.assertEqual(calls[1][0][1:4], ("repos/acme/widgets/pulls/13/requested_reviewers", "-X", "POST"))
        self.assertEqual(calls[1][1], {"reviewers": ["bob"]})
        self.assertEqual(calls[2][1], {"labels": ["needs-verification"]})
        self.assertEqual(calls[3][1], {"assignees": ["alice"]})
        self.assertEqual(calls[5], (("api", "repos/acme/widgets/labels", "-X", "POST", "--input", "-"),
                                    {"name": "needs-verification", "color": "5319E7", "description": "d"}))
        self.assertEqual(calls[6][1], {"body": "hi"})

    def test_a_snapshot_names_the_lists_a_page_limit_cut(self):
        def page(*nodes, more=False):
            return {"nodes": list(nodes), "pageInfo": {"hasNextPage": more}}
        said = {"author": {"login": "bob"}, "bodyText": "why?", "createdAt": "t", "url": "u"}
        pr = {"number": 12, "title": "Add gw", "bodyText": "Adds it.", "state": "OPEN", "isDraft": False,
              "createdAt": "c", "updatedAt": "u", "url": "x", "author": None,
              "baseRefName": "main", "baseRefOid": "b", "headRefName": "f", "headRefOid": "h",
              "mergeStateStatus": "CLEAN", "reviewDecision": None, "labels": page(), "assignees": page(),
              "reviewRequests": page({"requestedReviewer": {"slug": "core"}}, {"requestedReviewer": None}),
              "reviews": page(dict(said, state="COMMENTED", submittedAt="s", commit={"oid": "h"})),
              "comments": page(said, more=True),
              "reviewThreads": page({"isResolved": False, "comments": page(
                  dict(said, databaseId=9, path="gw.py", line=3), more=True)}),
              "closingIssuesReferences": page(), "commits": {"nodes": [{"commit": {"statusCheckRollup": None}}]}}
        with mock.patch("providers.github._graphql",
                        return_value={"repository": {"pullRequest": pr}}):
            got = GitHubProvider().pr_snapshot("acme/widgets", 12)
        self.assertEqual(got["incomplete"], ["comments", "thread comments"])
        self.assertEqual((got["author"], got["req"], got["state"]), (None, ["core"], "open"))
        self.assertEqual((got["threads"][0]["path"], got["threads"][0]["comments"][0]["id"]), ("gw.py", 9))
        self.assertEqual((got["reviews"][0]["commit"], got["reviews"][0]["t"]), ("h", "s"))
        self.assertEqual(got["checks"], {"state": None, "items": []})

    def test_the_new_reads_and_writes_speak_github(self):
        calls = []

        def gh(*args, stdin=None):
            calls.append((args, json.loads(stdin) if stdin else None))
            if "/timeline" in args[1]:
                return json.dumps([[{"event": "labeled"},
                                    {"event": "review_requested", "created_at": "t",
                                     "requested_reviewer": _user("bob"), "actor": _user("alice")}]])
            if "/compare/" in args[1]:
                return json.dumps({"files": [{"filename": "f%s" % i} for i in range(300)]})
            if "/contents/" in args[1]:
                return "text"
            if args[1] == "user":
                return "alice"
            if "/comments?" in args[1]:
                return json.dumps([[dict(COMMENTS[0], id=1), dict(COMMENTS[0], id=2, user=_user("bob")),
                                    dict(COMMENTS[0], id=3, created_at="2026-09-03T00:00:00Z")]])
            return json.dumps({"html_url": "u"})

        with mock.patch("providers.github._gh", side_effect=gh):
            p = GitHubProvider()
            self.assertEqual(p.pr_requests("a/w", 12), [{"who": "bob", "t": "t", "by": "alice"}])
            self.assertTrue(p.compare("a/w", "x", "y")["incomplete"])
            self.assertEqual(p.file_at("a/w", "d/a b.py", "feature/x"), "text")
            self.assertEqual(calls[-1][0][1], "repos/a/w/contents/d/a%20b.py?ref=feature%2Fx")
            p.comment_edit_last("a/w", 12, "new")
            self.assertEqual((calls[-1][0][1:4], calls[-1][1]),
                             (("repos/a/w/issues/comments/3", "-X", "PATCH"), {"body": "new"}))
            p.thread_reply("a/w", 12, 9, "ok")
            self.assertEqual(calls[-1][0][1], "repos/a/w/pulls/12/comments/9/replies")
            p.remove_reviewers("a/w", 12, ["bob"])
            self.assertEqual((calls[-1][0][3], calls[-1][1]), ("DELETE", {"reviewers": ["bob"]}))

    def test_a_gh_timeout_is_a_service_error(self):
        with mock.patch("providers.github.subprocess.run",
                        side_effect=subprocess.TimeoutExpired("gh", 90)):
            with self.assertRaises(RuntimeError):
                GitHubProvider().whoami()

    def test_pr_detail_shape(self):
        with mock.patch("providers.github._gh", side_effect=self.gh):
            pr = GitHubProvider().pr_detail("acme/widgets", 12)
        self.assertEqual(pr, dict(EXPECTED, merge="BLOCKED",
                                  closes=[{"issue": 4, "source": "provider"}]))

    def test_pulls_issue_and_diff(self):
        with mock.patch("providers.github._gh", side_effect=self.gh):
            p = GitHubProvider()
            self.assertEqual(p.pulls("acme/widgets")[0]["req"], ["bob"])
            issue = p.issue_detail("acme/widgets", 4)
            self.assertEqual(base.diff_paths(p.pr_diff("acme/widgets", 12)), ["server/gw.py"])
        self.assertEqual((issue["author"], issue["labels"], issue["comments"][0]["who"]),
                         ("dave", ["enhancement"], "alice"))


class ForgejoShapeTest(unittest.TestCase):
    def request(self, path, method="GET", params=None, fields=None, accept=None):
        table = {
            "/repos/acme/widgets/pulls/12": PULL,
            "/repos/acme/widgets/pulls/12/reviews": REVIEWS_FJ,
            "/repos/acme/widgets/pulls": [PULL],
            "/repos/acme/widgets/issues/4": ISSUE,
            "/repos/acme/widgets/issues/4/comments": COMMENTS,
            "/repos/acme/widgets": {"default_branch": "main"},
            "/user": _user("alice"),
        }
        if path.endswith(".diff"):
            return DIFF
        if params and params.get("page", 1) > 1:
            return "[]"
        return json.dumps(table[path])

    def provider(self):
        with mock.patch.dict(os.environ, {"FORGEJO_TOKEN": "t"}):
            return ForgejoProvider(host="hub.example")

    def test_pr_detail_has_the_same_shape_as_github(self):
        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_request", side_effect=self.request):
            pr = p.pr_detail("acme/widgets", 12)
        # same keys, one normalized value: bob reviewed, so the request
        # Forgejo never withdrew is not something anybody still owes.
        self.assertEqual(pr, dict(EXPECTED, merge="CLEAN", req=[],
                                  closes=[{"issue": 4, "source": "body"}]))

    def test_a_snapshot_has_the_same_shape_as_github(self):
        p = self.provider()
        review = dict(REVIEWS_FJ[0], id=5, comments_count=2, html_url="r")
        inline = [dict(COMMENTS[0], id=8, path="gw.py", position=3, resolver=None),
                  dict(COMMENTS[0], id=9, path="gw.py", position=3, resolver=_user("bob"))]

        def request(path, *args, **kw):
            if (kw.get("params") or {}).get("page", 1) > 1:
                return "[]"
            table = {"/repos/acme/widgets/pulls/12/reviews": [review],
                     "/repos/acme/widgets/pulls/12/reviews/5/comments": inline,
                     "/repos/acme/widgets/issues/12/comments": COMMENTS,
                     "/repos/acme/widgets/commits/%s/status" % ("h" * 40): {
                         "statuses": [{"context": "ci", "status": "failure"}]}}
            return json.dumps(table[path]) if path in table else self.request(path, *args, **kw)

        with mock.patch.object(ForgejoProvider, "_request", side_effect=request):
            got = p.pr_snapshot("acme/widgets", 12)
        doc = base.__doc__.split("PR snapshot")[1].split("Writes (")[0]
        for key in got:
            self.assertRegex(doc, r"\b%s\b" % key)
        self.assertEqual([(t["resolved"], t["path"], [c["id"] for c in t["comments"]]) for t in got["threads"]],
                         [(True, "gw.py", [8, 9])])
        self.assertEqual(got["closes"][0]["title"], "Need gw")
        self.assertEqual(got["checks"]["items"][0]["name"], "ci")

    def test_files_take_their_patch_from_the_diff(self):
        rows = json.dumps([{"filename": "server/gw.py", "additions": 1, "deletions": 0, "status": "added"}])
        with mock.patch.object(ForgejoProvider, "_request",
                               side_effect=lambda path, **kw: DIFF if path.endswith(".diff") else rows):
            got = self.provider().pr_files("acme/widgets", 12, patch=True)
        self.assertEqual(got[0]["patch"].strip(), "@@ -0,0 +1 @@\n+x")

    def test_merge_sends_delete_branch_as_a_bool(self):
        """Forgejo's form field is a Go bool: the string "true" comes back as
        a 422, so the body has to carry a real one."""
        p = self.provider()
        sent = []

        def record(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path, fields))
            if path.endswith("/merge"):
                return ""
            return self.request(path, method, params, None, accept)

        with mock.patch.object(ForgejoProvider, "_request", side_effect=record):
            p.merge("acme/widgets", 12, method="squash", delete_branch=True)
        self.assertEqual(sent[0], ("POST", "/repos/acme/widgets/pulls/12/merge",
                                   {"Do": "squash", "delete_branch_after_merge": True}))

    def test_an_issue_close_comments_then_closes(self):
        p = self.provider()
        sent = []

        def record(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path, fields))
            return json.dumps({"html_url": "https://hub/issues/4#c"})
        with mock.patch.object(ForgejoProvider, "_request", side_effect=record):
            p.issue_close("acme/widgets", 4, "Fixed by #12.")
        self.assertEqual([(m, path) for m, path, _ in sent],
                         [("POST", "/repos/acme/widgets/issues/4/comments"),
                          ("PATCH", "/repos/acme/widgets/issues/4")])
        self.assertEqual(sent[1][2], {"state": "closed"})

    def test_a_pr_close_comments_then_closes_the_pull(self):
        p = self.provider()
        sent = []

        def record(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path, fields))
            return json.dumps({"html_url": "https://hub/pulls/12#c"})
        with mock.patch.object(ForgejoProvider, "_request", side_effect=record):
            made = p.pr_close("acme/widgets", 12, "Superseded by #14.")
        self.assertEqual(made, {"url": "https://hub/pulls/12#c"})
        self.assertEqual(sent, [
            ("POST", "/repos/acme/widgets/issues/12/comments", {"body": "Superseded by #14."}),
            ("PATCH", "/repos/acme/widgets/pulls/12", {"state": "closed"})])

    def test_labels_are_the_repository_s_and_its_organization_s(self):
        """An item carries either kind, so a label is found, added and
        removed whichever it is; a user-owned repository has no
        organization, and that is not an error."""
        p = self.provider()
        sent = []

        def request(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path))
            if path == "/repos/acme/widgets/labels":
                return json.dumps([{"id": 7, "name": "bug", "description": "a defect"}])
            if path == "/orgs/acme/labels":
                return json.dumps([{"id": 90, "name": "wave/T1"}])
            if path == "/repos/acme/widgets/issues/4/labels" and method == "GET":
                return json.dumps([{"id": 90, "name": "wave/T1"}])
            return ""

        with mock.patch.object(ForgejoProvider, "_request", side_effect=request):
            self.assertEqual(p.labels("acme/widgets"),
                             [{"name": "bug", "description": "a defect"},
                              {"name": "wave/T1", "description": ""}])
            p.remove_label("acme/widgets", 4, "wave/T1")
            p.remove_label("acme/widgets", 4, "bug")
        self.assertEqual([s for s in sent if s[0] == "DELETE"],
                         [("DELETE", "/repos/acme/widgets/issues/4/labels/90")])

        for code in (403, 404):
            def no_org(path, method="GET", params=None, fields=None, accept=None):
                if path.startswith("/orgs/"):
                    raise RuntimeError("forgejo GET %s failed: HTTP %s" % (path, code))
                return json.dumps([{"id": 7, "name": "bug"}])
            with self.subTest(code=code), \
                    mock.patch.object(ForgejoProvider, "_request", side_effect=no_org):
                self.assertEqual([label["name"] for label in p.labels("alice/notes")], ["bug"])

    def test_milestones_speak_forgejo(self):
        p = self.provider()
        sent = []
        listed = [{"id": 9, "title": "Later", "state": "open", "open_issues": 0, "closed_issues": 0},
                  {"id": 4, "title": "Next release", "description": "d", "state": "open",
                   "open_issues": 2, "closed_issues": 1, "due_on": "2026-12-20T00:00:00Z"}]

        def request(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path, fields if method != "GET" else params))
            if path.endswith("/milestones") and method == "GET":
                return json.dumps(listed)
            if path.endswith("/issues") and method == "GET":
                return json.dumps([dict(ISSUE, number=4 if params["type"] == "issues" else 12)])
            return json.dumps(dict(listed[1], title=(fields or {}).get("title", "Next release"),
                                   state=(fields or {}).get("state", "open")))

        with mock.patch.object(ForgejoProvider, "_request", side_effect=request):
            rows = p.milestones("acme/widgets")
            items = p.milestone_items("acme/widgets", rows[0])
            p.set_milestone("acme/widgets", 4, rows[0]["id"])
            p.set_milestone("acme/widgets", 4, None)
            closed = p.milestone_update("acme/widgets", 4, title="release_1", state="closed")
            p.milestone_create("acme/widgets", "After", "what comes next")
        self.assertEqual(rows[0], {"id": 4, "title": "Next release", "description": "d",
                                   "state": "open", "open": 2, "closed": 1, "due": "2026-12-20"})
        self.assertEqual([m["title"] for m in rows], ["Next release", "Later"])
        self.assertEqual(items, {"issues": [{"n": 4, "title": "Need gw"}],
                                 "pulls": [{"n": 12, "title": "Need gw"}]})
        self.assertEqual(sent[1][2]["milestones"], "Next release")
        writes = [s for s in sent if s[0] != "GET"]
        self.assertEqual(writes, [
            ("PATCH", "/repos/acme/widgets/issues/4", {"milestone": 4}),
            ("PATCH", "/repos/acme/widgets/issues/4", {"milestone": 0}),
            ("PATCH", "/repos/acme/widgets/milestones/4", {"title": "release_1", "state": "closed"}),
            ("POST", "/repos/acme/widgets/milestones", {"title": "After",
                                                        "description": "what comes next"})])
        self.assertEqual((closed["title"], closed["state"]), ("release_1", "closed"))

    def test_a_review_uses_forgejos_event_names(self):
        p = self.provider()
        sent = []

        def record(path, method="GET", params=None, fields=None, accept=None):
            sent.append((method, path, fields))
            return json.dumps({"html_url": "https://hub/pulls/12#r"})
        with mock.patch.object(ForgejoProvider, "_request", side_effect=record):
            made = p.review("acme/widgets", 12, "approve", "", "abc")
        self.assertEqual(sent[0], ("POST", "/repos/acme/widgets/pulls/12/reviews",
                                   {"event": "APPROVED", "commit_id": "abc", "body": ""}))
        self.assertEqual(made, {"url": "https://hub/pulls/12#r"})

    def test_a_reviewer_who_answered_is_no_longer_pending(self):
        """Forgejo keeps `requested_reviewers` after the review lands; an
        approved PR must not read for ever as waiting on its reviewer."""
        pr = dict(PULL, requested_reviewers=[_user("bob"), _user("carol")])
        revs = [
            {"user": _user("bob"), "state": "REQUEST_REVIEW",
             "submitted_at": "2026-09-08T09:00:00Z"},
            {"user": _user("bob"), "state": "APPROVED",
             "submitted_at": "2026-09-08T10:45:00Z"},
            {"user": _user("carol"), "state": "REQUEST_REVIEW",
             "submitted_at": "2026-09-08T09:00:00Z"},
        ]
        self.assertEqual(forgejo._pending_req(pr, revs), ["carol"])

    def test_a_re_request_after_an_approval_is_pending_again(self):
        pr = dict(PULL, requested_reviewers=[_user("bob")])
        revs = [
            {"user": _user("bob"), "state": "APPROVED",
             "submitted_at": "2026-09-08T10:45:00Z"},
            {"user": _user("bob"), "state": "REQUEST_REVIEW",
             "submitted_at": "2026-09-08T12:00:00Z"},
        ]
        self.assertEqual(forgejo._pending_req(pr, revs), ["bob"])

    def test_a_request_with_no_review_record_stays_pending(self):
        pr = dict(PULL, requested_reviewers=[_user("bob")])
        self.assertEqual(forgejo._pending_req(pr, []), ["bob"])

    def test_the_queue_row_reports_an_approved_pr_as_nobody_s_wait(self):
        p = self.provider()
        row = p._row("acme/widgets", PULL, REVIEWS_FJ)
        self.assertEqual((row["decision"], row["req"]), ("APPROVED", []))
        self.assertEqual(verdicts.verdict(row, "alice")[:2], ("merge it", "ready"))

    def test_admin_queue_includes_only_unreviewed_prs_without_a_reviewer(self):
        p = self.provider()
        pulls = [dict(PULL, number=n, user=_user(author), requested_reviewers=requested)
                 for n, author, requested in (
                     (12, "alice", [_user("bob")]),
                     (13, "bob", []),
                     (14, "carol", [_user("dave")]),
                     (15, "erin", []))]

        def get(path, **params):
            if path == "/repos/acme/widgets/pulls":
                return pulls
            if path == "/repos/acme/widgets":
                return {"permissions": {"admin": admin}}
            return REVIEWS_FJ if path.endswith("/15/reviews") else []

        with mock.patch.object(p, "_get", side_effect=get):
            admin = True
            rows = p.queue("acme/widgets", "alice")["rows"]
            self.assertEqual({row["n"] for row in rows}, {12, 13})
            orphan = next(row for row in rows if row["n"] == 13)
            self.assertEqual(orphan["req"], [])
            self.assertTrue(orphan["maintainer_review"])
            self.assertEqual(verdicts.verdict(orphan, "alice"),
                             ("review it (maintainer)", "attention", "asks"))
            self.assertEqual(verdicts.block_of({"todo": "review it (maintainer)"}),
                             "Review da fare")

            admin = False
            self.assertEqual([row["n"] for row in p.queue("acme/widgets", "alice")["rows"]],
                             [12])

    def test_the_rest_of_the_verbs(self):
        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_request", side_effect=self.request):
            self.assertEqual(p.whoami(), "alice")
            self.assertEqual(p.default_branch("acme/widgets"), "main")
            self.assertEqual(p.pulls("acme/widgets")[0]["n"], 12)
            self.assertEqual(p.issue_detail("acme/widgets", 4)["comments"][0]["body"], "on it")
            self.assertEqual(base.diff_paths(p.pr_diff("acme/widgets", 12)), ["server/gw.py"])

    def test_lists_and_reviews_include_later_pages(self):
        def request(path, **kwargs):
            params = kwargs.get("params") or {}
            page = params.get("page", 1)
            if page > 2:
                return "[]"
            if path.endswith("/reviews"):
                return json.dumps([REVIEWS_FJ[page - 1]])
            if path.endswith("/pulls"):
                return json.dumps([dict(PULL, user=_user("other" if page == 1 else "alice"))])
            return self.request(path, **kwargs)

        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_request", side_effect=request), \
             mock.patch("providers.forgejo.PAGE", 1), \
             mock.patch("gw.get_provider", return_value=p):
            pr = p.pr_detail("acme/widgets", 12)
            code, out, err = run("--provider", "forgejo", "--repo", "hub.example/acme/widgets",
                                 "pr", "list", "--mine")
        self.assertEqual(pr["decision"], "APPROVED")
        self.assertEqual(len(pr["reviews"]), 2)
        self.assertEqual(code, 0, err)
        self.assertEqual([row["author"] for row in json.loads(out)], ["alice"])

    def test_get_fields_are_query_parameters(self):
        p = self.provider()
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = b"[]"
            p.api("repos/acme/widgets/issues?limit=10", fields={"state": "open"})
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://hub.example/api/v1/repos/acme/widgets/issues?limit=10&state=open")
        self.assertIsNone(request.data)

    def test_a_dismissed_approval_is_not_an_approval(self):
        p = self.provider()
        dismissed = [dict(REVIEWS_FJ[0], state="APPROVED", dismissed=True)]
        with mock.patch.object(ForgejoProvider, "_get_all", return_value=dismissed), \
             mock.patch.object(ForgejoProvider, "_get", return_value=PULL):
            detail = p.pr_detail("acme/widgets", 12)
        self.assertEqual([r["state"] for r in detail["reviews"]], ["DISMISSED"])
        self.assertEqual(detail["decision"], "REVIEW_REQUIRED")
        self.assertNotEqual(p._row("acme/widgets", PULL, dismissed)["decision"], "APPROVED")

    def test_issue_comments_are_read_in_one_call(self):
        p = self.provider()
        calls = []

        def request(path, method="GET", params=None, fields=None, accept=None):
            calls.append((path, params))
            return self.request(path, method, params, fields, accept)

        with mock.patch.object(ForgejoProvider, "_request", side_effect=request):
            issue = p.issue_detail("acme/widgets", 4)
        self.assertEqual(len(issue["comments"]), 1)
        self.assertEqual([c for c in calls if c[0].endswith("/comments")],
                         [("/repos/acme/widgets/issues/4/comments", {})])

    def test_who_may_merge_is_what_the_branch_says(self):
        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_request",
                               return_value='{"user_can_merge": false}') as request:
            self.assertIs(p.can_land("acme/widgets", "alice", "release/1"), False)
        self.assertEqual(request.call_args.args[0], "/repos/acme/widgets/branches/release%2F1")

    def test_a_short_page_ends_the_pagination(self):
        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_get", return_value=[PULL]) as get:
            self.assertEqual(len(p._get_all("/repos/acme/widgets/pulls")), 1)
        get.assert_called_once()

    def test_writes_speak_forgejo_ids_prefixes_and_replacing_patches(self):
        calls = []

        def request(path, method="GET", params=None, fields=None, accept=None):
            calls.append((method, path, fields))
            if path.endswith("/labels") and method == "GET":
                return json.dumps([{"id": 7, "name": "bug"}])
            if method == "GET":
                return json.dumps(dict(PULL, assignees=[_user("alice")]))
            return json.dumps({"number": 13, "html_url": "https://hub.example/acme/widgets/pulls/13"})

        p = self.provider()
        with mock.patch.object(ForgejoProvider, "_request", side_effect=request):
            self.assertEqual(p.pr_create("acme/widgets", "t", "b", "fix/3", "main", draft=True)["n"], 13)
            p.add_labels("acme/widgets", 13, ["bug"])
            p.add_assignees("acme/widgets", 13, ["bob", "alice"], pull=True)
            p.label_ensure("acme/widgets", "bug", "5319E7", "d")
            p.label_ensure("acme/widgets", "new", "5319E7", "d")
            with self.assertRaises(RuntimeError):
                p.add_labels("acme/widgets", 13, ["missing"])
        writes = [c for c in calls if c[0] != "GET"]
        self.assertEqual(writes[0], ("POST", "/repos/acme/widgets/pulls",
                                     {"title": "WIP: t", "body": "b", "head": "fix/3", "base": "main"}))
        self.assertEqual(writes[1], ("POST", "/repos/acme/widgets/issues/13/labels", {"labels": [7]}))
        self.assertEqual(writes[2], ("PATCH", "/repos/acme/widgets/pulls/13", {"assignees": ["alice", "bob"]}))
        posts = [c for c in calls if c[0] == "POST" and c[1] == "/repos/acme/widgets/labels"]
        self.assertEqual(posts, [("POST", "/repos/acme/widgets/labels",
                                  {"name": "new", "color": "#5319E7", "description": "d"})])

    def test_transport_errors_are_service_errors_not_tracebacks(self):
        p = self.provider()
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("refused")):
            with self.assertRaises(RuntimeError) as ctx:
                p.whoami()
        self.assertIn("refused", str(ctx.exception))
        with mock.patch.object(ForgejoProvider, "_request", return_value="<html>"):
            with self.assertRaises(RuntimeError):
                p.whoami()

    def test_issues_walk_every_page(self):
        p = self.provider()
        pages = {1: [dict(ISSUE, number=n) for n in range(1, 51)], 2: [dict(ISSUE, number=51)]}
        with mock.patch.object(ForgejoProvider, "_get", side_effect=lambda path, **k: pages[k["page"]]):
            got = p.issues("acme/widgets")
        self.assertEqual((got["total"], got["truncated"]), (51, False))

    def test_the_keychain_item_names_the_host_and_holds_the_token(self):
        def security(*args):
            if args == ("-a", "hub.genro.com", "-w"):
                return "tok\n"
            return 'keychain: "x"\n    "acct"<blob>="hub.genro.com"\n    "svce"<blob>="FORGEJO_TOKEN"\n'

        with mock.patch.dict(os.environ, {"FORGEJO_URL": "", "FORGEJO_TOKEN": ""}), \
             mock.patch("providers.forgejo._keychain", side_effect=security):
            self.assertEqual(ForgejoProvider.hosts(), ["hub.genro.com"])
            self.assertEqual(detect.provider_for("hub.genro.com"), "forgejo")
            p = ForgejoProvider()
            self.assertEqual((p.base, p.token), ("https://hub.genro.com", "tok"))
            other = ForgejoProvider(host="other.example")
        self.assertEqual(other.base, "https://other.example")

    def test_a_draft_that_is_not_mergeable_is_unknown_not_dirty(self):
        merge = ForgejoProvider._merge
        self.assertEqual(merge({"mergeable": False, "draft": True}), "UNKNOWN")
        self.assertEqual(merge({"mergeable": False, "draft": False}), "DIRTY")
        self.assertEqual(merge({"mergeable": True, "draft": True}), "CLEAN")

    def test_the_environment_wins_over_the_keychain(self):
        with mock.patch.dict(os.environ, {"FORGEJO_URL": "http://f:3000", "FORGEJO_TOKEN": "env"}), \
             mock.patch("providers.forgejo._keychain", side_effect=AssertionError("asked")):
            self.assertEqual(ForgejoProvider().token, "env")

    def test_the_provider_addresses_the_origin_host(self):
        self.assertEqual(self.provider().base, "https://hub.example")
        with mock.patch.dict(os.environ, {"FORGEJO_TOKEN": ""}):
            with self.assertRaises(SystemExit):
                ForgejoProvider(host="hub.example")


if __name__ == "__main__":
    unittest.main()
