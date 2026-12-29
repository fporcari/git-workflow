"""gw release: the plan, the check around the merge, the ledger.

    python3 -m unittest tests.test_release -v      (from server/)

The plan runs on a real clone with a real origin: what conflicts with what is
git's answer, not a mock's.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import deskstate                                    # noqa: E402
import gw                                           # noqa: E402
import release                                      # noqa: E402
from providers.base import checks_state             # noqa: E402
from providers.forgejo import ForgejoProvider       # noqa: E402
from providers.github import GitHubProvider         # noqa: E402

REPO = "acme/widgets"


def git(cwd, *args):
    out = subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.test",
                          "-c", "commit.gpgsign=false") + args,
                         capture_output=True, text=True, cwd=cwd)
    if out.returncode:
        raise AssertionError(out.stderr)
    return out.stdout.strip()


class Service:
    """The provider's reads, over the PRs a test opens."""

    def __init__(self):
        self.prs, self.inside, self.issues, self.red = {}, set(), [], set()
        self.titles = ["Next release"]

    def whoami(self):
        return "alice"

    def default_branch(self, repo):
        return "main"

    def milestones(self, repo, state="open"):
        return [{"id": i, "title": title} for i, title in enumerate(self.titles, 1)]

    def milestone_items(self, repo, milestone):
        return {"issues": self.issues, "pulls": [{"n": n, "title": "t"} for n in self.inside]}

    def pulls(self, repo, state="open"):
        return [dict(pr, base=pr["base"]["ref"], head=pr["head"]["ref"])
                for pr in self.prs.values() if pr["state"] == "open"]

    def pr_detail(self, repo, n):
        return self.prs[n]

    def checks(self, repo, ref):
        return checks_state([("ci", "failure" if ref in self.red else "success")])


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state = mock.patch.object(deskstate, "STATE_DIR", Path(tmp.name, "state"))
        state.start()
        self.addCleanup(state.stop)
        self.origin, self.clone = Path(tmp.name, "origin"), Path(tmp.name, "clone")
        self.origin.mkdir()
        git(self.origin, "init", "-q", "-b", "main")
        self.commit({"a.py": "one\n", "notes.md": "one\n", "out/book.html": "one\n",
                     "CLAUDE.md": "release-generated: out/*.html <- make book\n"})
        git(tmp.name, "clone", "-q", str(self.origin), str(self.clone))
        self.service = Service()

    def commit(self, files):
        for name, text in files.items():
            path = Path(self.origin, name)
            path.parent.mkdir(exist_ok=True)
            path.write_text(text)
        git(self.origin, "add", "-A")
        git(self.origin, "commit", "-q", "-m", "change")
        return git(self.origin, "rev-parse", "HEAD")

    def pr(self, n, files, milestone=True, **fields):
        git(self.origin, "switch", "-q", "-c", "b%d" % n, "main")
        sha = self.commit(files)
        git(self.origin, "update-ref", "refs/pull/%d/head" % n, sha)
        git(self.origin, "switch", "-q", "main")
        self.service.prs[n] = dict({
            "n": n, "title": "PR %d" % n, "author": "bob", "url": None, "state": "open",
            "draft": False, "labels": [], "base": {"ref": "main", "sha": "x"},
            "head": {"ref": "b%d" % n, "sha": sha}, "merge": "CLEAN", "decision": None,
            "reviews": [], "closes": []}, **fields)
        if milestone:
            self.service.inside.add(n)
        return sha

    def plan(self, **kw):
        got = release.plan(self.service, REPO, cwd=str(self.clone), **kw)
        return got, {row["n"]: row for row in got["pulls"]}

    def test_the_milestone_and_the_label_make_the_release_and_nothing_else(self):
        self.pr(4, {"d.py": "4\n"}, closes=[{"issue": 40}])
        self.pr(5, {"e.py": "5\n"}, milestone=False, labels=["release"])
        self.pr(6, {"f.py": "6\n"}, milestone=False)
        self.service.issues = [{"n": 40, "title": "t"}, {"n": 41, "title": "t"}]
        got, rows = self.plan()
        self.assertEqual({n: (r["state"], r["from"], r["merge"]) for n, r in rows.items()},
                         {4: ("in", ["milestone"], "clean"), 5: ("in", ["label"], "clean")})
        self.assertEqual([row["n"] for row in got["uncovered"]], [41])
        self.assertEqual(got["left_out"], [])       # 6 is bob's, not the user's
        self.assertEqual(got["base_sha"], git(self.origin, "rev-parse", "main"))

    def test_what_is_out_and_what_is_the_user_s_word(self):
        red = self.pr(4, {"d.py": "4\n"})
        self.service.red.add(red)
        self.pr(5, {"e.py": "5\n"}, draft=True)
        self.pr(6, {"f.py": "6\n"}, base={"ref": "develop", "sha": "x"})
        self.pr(7, {"g.py": "7\n"}, decision="CHANGES_REQUESTED", reviews=[
            {"who": "carol", "state": "CHANGES_REQUESTED"}, {"who": "dan", "state": "CHANGES_REQUESTED"},
            {"who": "dan", "state": "APPROVED"}])
        _, rows = self.plan()
        self.assertEqual({n: (r["state"], r["reasons"]) for n, r in rows.items()}, {
            4: ("ask", ["checks failing: ci"]), 5: ("out", ["still a draft"]),
            6: ("out", ["its base is develop, not main"]),
            7: ("ask", ["changes requested by carol"])})

    def test_needs_verification_ships_and_goes_to_the_tester(self):
        self.pr(4, {"d.py": "4\n"}, labels=["needs-verification"])
        _, rows = self.plan()
        self.assertEqual((rows[4]["state"], rows[4]["for_the_tester"]), ("in", True))

    def test_a_conflict_names_the_file_its_kind_and_the_other_pr(self):
        self.pr(4, {"a.py": "four\n", "notes.md": "four\n", "out/book.html": "four\n"})
        self.pr(5, {"a.py": "five\n", "notes.md": "five\n", "out/book.html": "five\n"})
        self.pr(6, {"z.py": "6\n"})
        _, rows = self.plan()
        self.assertEqual([rows[n]["merge"] for n in (4, 5, 6)], ["clean", "conflict", "clean"])
        self.assertEqual({c["path"]: (c["kind"], c["with"]) for c in rows[5]["conflicts"]}, {
            "a.py": ("code", [4]), "notes.md": ("prose", [4]), "out/book.html": ("generated", [4])})

    def test_a_conflict_with_the_base_names_no_pr(self):
        self.pr(4, {"a.py": "four\n"})
        self.commit({"a.py": "base moved\n"})
        _, rows = self.plan()
        self.assertEqual(rows[4]["conflicts"], [{"path": "a.py", "kind": "code", "with": []}])

    def test_several_milestones_are_never_guessed(self):
        self.service.titles = ["One", "Two"]
        with self.assertRaisesRegex(RuntimeError, "'One', 'Two'"):
            self.plan()
        self.assertEqual(self.plan(milestone="Two")[0]["milestone"], "Two")

    def test_the_user_s_own_prs_left_behind_are_named(self):
        self.pr(4, {"d.py": "4\n"}, author="alice")
        self.pr(5, {"e.py": "5\n"}, milestone=False, author="alice")
        self.pr(6, {"f.py": "6\n"}, milestone=False, author="alice",
                base={"ref": "live", "sha": "x"})
        self.pr(9, {"r.py": "9\n"}, milestone=False, author="alice",
                head={"ref": "release_2212261030", "sha": "x"})
        got, rows = self.plan()
        self.assertEqual(list(rows), [4])
        self.assertEqual([(r["n"], r["base"]) for r in got["left_out"]], [(5, "main"), (6, "live")])

    def test_an_open_release_pr_is_found(self):
        self.pr(9, {"r.py": "9\n"}, milestone=False, head={"ref": "release_2212261030", "sha": "x"})
        self.assertEqual([row["n"] for row in self.plan()[0]["open_release"]], [9])

    def test_a_commit_pushed_after_the_build_is_not_shipped(self):
        """The one that would be lost: its PR stays open after the merge, and
        closing it by hand as shipped would drop what was pushed."""
        built = {n: self.pr(n, {"p%d.py" % n: "x\n"}) for n in (4, 5)}
        for n, sha in built.items():
            release.write(REPO, ["status=in", "sha=%s" % sha], [n])
        release.write(REPO, ["base_sha=%s" % git(self.origin, "rev-parse", "main")])
        before = release.status(self.service, REPO, cwd=str(self.clone))
        self.assertEqual((before["base_moved"], [p["moved"] for p in before["pulls"]]),
                         (False, [False, False]))
        git(self.origin, "switch", "-q", "b5")
        late = self.commit({"late.py": "x\n"})
        git(self.origin, "update-ref", "refs/pull/5/head", late)
        self.service.prs[5]["head"]["sha"] = late
        git(self.origin, "switch", "-q", "main")
        for sha in built.values():
            git(self.origin, "merge", "-q", "--no-ff", "--no-edit", sha)
        after = release.status(self.service, REPO, cwd=str(self.clone))
        self.assertTrue(after["base_moved"])
        self.assertEqual({p["n"]: (p["moved"], p["landed"]) for p in after["pulls"]},
                         {4: (False, True), 5: (True, False)})

    def test_the_ledger_survives_and_carries_what_is_not_live(self):
        self.assertEqual(release.show(REPO), {})
        release.write(REPO, ["milestone=Next release", "step=lanes", "name=release_2212261030"])
        release.write(REPO, ["status=running", "session=local_1"], [40, 41])
        release.write(REPO, ["status=live", "pr=#7", "session="], [40])
        self.assertEqual(release.show(REPO)["items"], {
            "40": {"status": "live", "pr": 7}, "41": {"status": "running", "session": "local_1"}})
        self.assertEqual(release.done(REPO), {"archived": "release_2212261030", "left": [41]})
        self.assertEqual((release.show(REPO)["items"].keys(), release.show(REPO)["milestone"]),
                         ({"41"}, "Next release"))
        release.write(REPO, ["status=closed"], [41])
        self.assertEqual(release.done(REPO)["left"], [])
        self.assertEqual(release.show(REPO), {})
        with self.assertRaisesRegex(RuntimeError, "no release in progress"):
            release.done(REPO)

    def test_the_ledger_takes_only_its_own_words(self):
        for pairs, items in ((["step=somewhere"], ()), (["colour=red"], ()), (["status=in"], ()),
                             (["status=maybe"], (3,)), (["pr=seven"], ()), (["step"], ())):
            with self.assertRaises(RuntimeError):
                release.write(REPO, pairs, items)
        self.assertEqual(release.show(REPO), {})

    def test_the_verbs_reach_the_module(self):
        for argv, name in ((["release", "plan", "--milestone", "T"], "cmd_release_plan"),
                           (["release", "status"], "cmd_release_status"),
                           (["release", "show"], "cmd_release_show"),
                           (["release", "set", "--item", "3", "status=in"], "cmd_release_set"),
                           (["release", "done"], "cmd_release_done"), (["checks", "7"], "cmd_checks")):
            self.assertEqual(gw.build_parser().parse_args(argv).run.__name__, name)


class ChecksTest(unittest.TestCase):
    def test_github_reads_runs_and_statuses(self):
        provider = GitHubProvider.__new__(GitHubProvider)
        answers = {"check-runs": {"check_runs": [
            {"name": "test", "status": "completed", "conclusion": "success"},
            {"name": "docs", "status": "completed", "conclusion": "skipped"},
            {"name": "lint", "status": "in_progress", "conclusion": None}]},
            "status": {"statuses": [{"context": "deploy", "state": "error"}]}}
        with mock.patch.object(GitHubProvider, "_rest",
                               lambda self, path: answers[path.split("?")[0].rsplit("/", 1)[1]]):
            self.assertEqual(provider.checks(REPO, "abc"),
                             {"state": "failure", "failing": ["deploy"], "pending": ["lint"]})

    def test_forgejo_reads_the_combined_status_and_none_is_none(self):
        provider = ForgejoProvider.__new__(ForgejoProvider)
        for statuses, want in (([], None), ([("build", "success")], "success"),
                               ([("build", "pending")], "pending"), ([("build", "error")], "failure")):
            found = {"statuses": [{"context": c, "status": s} for c, s in statuses]}
            with mock.patch.object(ForgejoProvider, "_get", return_value=found):
                self.assertEqual(provider.checks(REPO, "abc")["state"], want)


if __name__ == "__main__":
    unittest.main()
