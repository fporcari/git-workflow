"""Two loops side by side: what one is about to touch, the other leaves alone."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import deskstate  # noqa: E402

REPO = "desk-tests/claims"
ONE, TWO = "run:issue-loop:1145", "run:pr-loop:1099"


class Claims(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.env = dict(os.environ, GIT_WORKFLOW_STATE_DIR=scratch.name)
        patched = mock.patch.object(deskstate, "STATE_DIR", Path(scratch.name))
        patched.start()
        self.addCleanup(patched.stop)

    def cli(self, action, loop, *args):
        out = subprocess.run(
            [sys.executable, str(HERE.parent / "claims.py"), action,
             "--repo", REPO, "--loop", loop, *args],
            capture_output=True, text=True, check=True, env=self.env)
        return json.loads(out.stdout)

    def test_the_same_file_goes_to_one_loop(self):
        self.assertEqual(self.cli("take", ONE, "--n", "1145", "a.py", "b.py"), {"ok": True})
        self.assertEqual(self.cli("take", TWO, "--n", "1099", "b.py", "c.py"),
                         {"ok": False, "conflicts": [{"loop": ONE, "n": 1145, "on": ["b.py"]}]})
        self.assertEqual(self.cli("list", ONE)["claims"], {}, "a refused claim leaves nothing")
        self.cli("release", ONE, "--n", "1145")
        self.assertEqual(self.cli("take", TWO, "--n", "1099", "b.py"), {"ok": True})

    def test_merges_on_one_base_take_turns(self):
        self.cli("take", ONE, "--n", "1", "base:develop")
        self.assertFalse(self.cli("take", TWO, "--n", "2", "base:develop")["ok"])
        self.assertTrue(self.cli("take", TWO, "--n", "2", "base:master")["ok"])

    def test_an_item_is_its_own_claim(self):
        self.cli("take", ONE, "--n", "1145", "a.py")
        self.assertFalse(self.cli("take", TWO, "--n", "1099", "z.py", "#1145")["ok"])

    def test_a_loop_never_conflicts_with_itself(self):
        self.cli("take", ONE, "--n", "1", "a.py")
        self.assertTrue(self.cli("take", ONE, "--n", "2", "a.py")["ok"])

    def test_closing_the_loop_releases_what_it_held(self):
        self.cli("take", ONE, "--n", "1145", "a.py")
        deskstate.close_request(REPO, ONE, "done", "1 PR")
        self.assertTrue(self.cli("take", TWO, "--n", "1099", "a.py")["ok"])

    def test_a_claim_nobody_renewed_falls(self):
        self.cli("take", ONE, "--n", "1145", "a.py")
        def age(state):
            state["claims"][ONE]["1145"]["epoch"] = time.time() - deskstate.CLAIM_STALE - 1
        deskstate.update(REPO, age)
        self.assertTrue(self.cli("take", TWO, "--n", "1099", "a.py")["ok"])

    def test_the_list_names_the_rows_of_the_other_loops(self):
        for ns in ([1145], [1128, 1059]):
            deskstate.request(REPO, deskstate.loop_key("issue-loop", ns), "run", None,
                              via="job", payload={"flow": "issue-loop", "ns": ns})
        self.assertEqual(self.cli("list", ONE)["rows"],
                         {"1059": "run:issue-loop:1059-1128", "1128": "run:issue-loop:1059-1128"})


if __name__ == "__main__":
    unittest.main()
