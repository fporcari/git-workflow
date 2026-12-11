"""Cleanup cross-check tests — stdlib unittest, plain rows and a real git.

    python3 -m unittest tests.test_cleanup -v      (from server/)
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import cleanup                     # noqa: E402


def issue(n, title="An issue", labels=(), **more):
    return dict({"n": n, "title": title, "labels": list(labels), "assignees": [],
                 "author": "dave", "url": "u/%s" % n}, **more)


def detail(n, closes=(), author="alice", **more):
    return dict({"n": n, "title": "A change", "author": author, "labels": [],
                 "base": {"ref": "main", "sha": "b"}, "head": {"ref": "fix/%s" % n, "sha": None},
                 "merge": "CLEAN", "closes": [{"issue": i} for i in closes], "url": "u/%s" % n},
                **more)


def merged(n, closes, base="main", **more):
    return dict({"n": n, "base": base, "closes": [{"issue": i} for i in closes]}, **more)


class IssueFactsTest(unittest.TestCase):
    def state(self, links, row=None):
        return cleanup.issue_facts([row or issue(3)], links, "main")[0]

    def test_a_merge_on_the_default_branch_is_a_fix(self):
        row = self.state({"merged": [merged(7, [3])]})
        self.assertEqual((row["state"], row["merged_prs"]),
                         ("fixed", [{"n": 7, "base": "main", "released": True}]))

    def test_a_merge_on_another_base_waits_for_its_release(self):
        self.assertEqual(self.state({"merged": [merged(7, [3], base="develop")]})["state"],
                         "in_trial")
        self.assertEqual(self.state({"merged": [merged(7, [3], base="develop",
                                                       released=True)]})["state"], "fixed")

    def test_an_issue_of_another_repository_is_not_this_one(self):
        links = {"merged": [{"n": 7, "base": "main",
                             "closes": [{"issue": 3, "repo": "acme/other"}]}]}
        self.assertEqual(self.state(links)["state"], "open")

    def test_an_open_pr_is_not_a_fix(self):
        row = self.state({"open": [detail(9, [3])]})
        self.assertEqual((row["state"], row["open_prs"]), ("open_pr", [9]))

    def test_the_provider_s_own_merged_links_count(self):
        row = self.state({}, issue(3, merged_prs=[{"n": 5, "base": "main"}]))
        self.assertEqual(row["state"], "fixed")


class PullFactsTest(unittest.TestCase):
    def rows(self, details, open_issues=(), links=None, complete=True):
        return cleanup.pull_facts(details, set(open_issues), links or {}, "alice", None,
                                  complete=complete)

    def test_every_closed_issue_makes_it_superseded_and_names_who_closed_them(self):
        row = self.rows([detail(9, [3, 4])], links={"merged": [merged(7, [3]), merged(9, [4])]})[0]
        self.assertEqual(row["state"], "superseded")
        self.assertEqual([c["closed_by"] for c in row["closes"]], [[7], []])

    def test_one_open_issue_keeps_it_open(self):
        self.assertEqual(self.rows([detail(9, [3, 4])], open_issues=[4])[0]["state"], "open")

    def test_a_pr_that_closes_nothing_is_never_superseded(self):
        self.assertEqual(self.rows([detail(9)])[0]["state"], "open")

    def test_a_truncated_issue_list_proves_nothing_closed(self):
        row = self.rows([detail(9, [3])], complete=False)[0]
        self.assertEqual((row["state"], row["closes"][0]["state"]), ("open", "unknown"))

    def test_mine_is_the_authenticated_author(self):
        rows = self.rows([detail(9), detail(10, author="carol")])
        self.assertEqual([r["mine"] for r in rows], [True, False])


class LabelFactsTest(unittest.TestCase):
    def test_two_labels_of_one_scoped_group_are_reported(self):
        row = cleanup.issue_facts([issue(3, labels=["wave/T1", "wave/T2", "kind:bug", "bug"])],
                                  {}, "main")[0]
        self.assertEqual(row["label_hints"]["same_group"], [["wave/T1", "wave/T2"]])

    def test_a_title_that_names_a_type_no_label_carries(self):
        def hints(*a, **k):
            return cleanup.issue_facts([issue(3, *a, **k)], {}, "main")[0]["label_hints"]
        self.assertEqual(hints("[BUG] it breaks")["title_says"], "DEFECT")
        self.assertIsNone(hints("[BUG] it breaks", labels=["bug"])["title_says"])
        self.assertIsNone(hints("It breaks")["title_says"])

    def test_the_inventory_counts_and_keeps_a_label_only_met_on_an_item(self):
        issues = cleanup.issue_facts([issue(3, labels=["bug", "org-wide"])], {}, "main")
        got = cleanup.label_inventory([{"name": "bug", "description": "a defect"},
                                       {"name": "unused", "description": ""}], issues, [])
        self.assertEqual(got, [
            {"name": "bug", "description": "a defect", "issues": 1, "pulls": 0},
            {"name": "org-wide", "description": "", "issues": 1, "pulls": 0},
            {"name": "unused", "description": "", "issues": 0, "pulls": 0}])


class AddsNothingTest(unittest.TestCase):
    """The squash case: the branch's commits are not on the base, its
    content is."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cwd = self.tmp.name
        self.git("init", "-q", "-b", "main")
        self.commit("a.txt", "one\n", "first")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")

    def git(self, *args):
        out = subprocess.run(("git", "-c", "user.name=t", "-c", "user.email=t@example.test",
                              "-c", "commit.gpgsign=false") + args,
                             capture_output=True, text=True, cwd=self.cwd)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def commit(self, name, text, message):
        Path(self.cwd, name).write_text(text)
        self.git("add", name)
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def branch_then_squash(self):
        self.git("switch", "-q", "-c", "fix")
        head = self.commit("b.txt", "two\n", "the fix")
        self.git("switch", "-q", "main")
        return head

    def test_a_squashed_branch_adds_nothing(self):
        if cleanup._git(self.cwd, "merge-tree", "--write-tree", "HEAD", "HEAD").returncode:
            self.skipTest("this git has no merge-tree --write-tree")
        head = self.branch_then_squash()
        self.assertIs(cleanup.adds_nothing(self.cwd, "main", head), False)
        self.commit("b.txt", "two\n", "the fix, squashed")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertIs(cleanup.adds_nothing(self.cwd, "main", head), True)

    def test_a_conflict_is_not_nothing(self):
        if cleanup._git(self.cwd, "merge-tree", "--write-tree", "HEAD", "HEAD").returncode:
            self.skipTest("this git has no merge-tree --write-tree")
        self.git("switch", "-q", "-c", "fix")
        head = self.commit("a.txt", "theirs\n", "one way")
        self.git("switch", "-q", "main")
        self.commit("a.txt", "ours\n", "another way")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertIs(cleanup.adds_nothing(self.cwd, "main", head), False)

    def test_what_the_clone_does_not_have_says_nothing(self):
        self.assertIsNone(cleanup.adds_nothing(None, "main", "abc"))
        self.assertIsNone(cleanup.adds_nothing(self.cwd, "main", "0" * 40))
        self.assertIsNone(cleanup.adds_nothing(self.cwd, "gone", self.git("rev-parse", "HEAD")))


if __name__ == "__main__":
    unittest.main()
