"""Exercise nightly promotion using real divergent Git branches and a fake forge.

Run with python3 -m unittest discover -s scripts/tests -p test_working_on_publish.py.
The fixture covers unrelated beta work, check failures and timeouts, a moved
PR head, and restarting after beta merged but main did not.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import working_on_publish as wp  # noqa: E402


DATA = Path("site/src/data/working-on.json")
DAY = dt.date(2026, 12, 11)
OLD = b'{"refreshedOn":"2026-11-25"}\n'
NEW = b'{"refreshedOn":"2026-12-11"}\n'
REMOTE = wp.Remote("forge.example", "KanterLabs", "portfolio")


def git(cwd, *args):
    return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()


class Forge:
    def __init__(self, checkout, origin):
        self.checkout = checkout
        self.origin = origin
        self.pulls = {}
        self.merges = []
        self.state = {"beta": "success", "main": "success"}
        self.moved_head = False

    def ref(self, branch):
        return git(self.origin, "rev-parse", "refs/heads/" + branch)

    def __call__(self, method, path, body=None):
        parts = path.split("/")
        if method == "GET" and path.startswith("/pulls?"):
            return [pr for pr in self.pulls.values() if not pr["merged"]]
        if method == "POST" and path == "/pulls":
            base, head = body["base"], body["head"]
            number = len(self.pulls) + 1
            self.pulls[number] = {
                "number": number, "state": "open", "merged": False,
                "head": {"ref": head, "sha": self.ref(head),
                         "repo": {"full_name": "KanterLabs/portfolio"}},
                "base": {"ref": base, "sha": self.ref(base)},
            }
            return self.pulls[number]
        if method == "GET" and path.startswith("/branches/"):
            return {"protected": True, "enable_status_check": True, "status_check_contexts": ["ci"]}
        if method == "GET" and path.startswith("/commits/"):
            pr = next(pr for pr in self.pulls.values() if pr["head"]["sha"] == parts[2])
            return {"statuses": [{"context": "ci", "status": self.state[pr["base"]["ref"]]}]}
        if parts[1] == "pulls":
            pr = self.pulls[int(parts[2])]
            base, head = pr["base"]["ref"], pr["head"]["ref"]
            pr["base"]["sha"] = self.ref(base)
            pr["head"]["sha"] = "f" * 40 if self.moved_head else self.ref(head)
            if method == "GET" and len(parts) == 3:
                return pr
            if method == "GET" and parts[3].startswith("files"):
                return [{"filename": str(DATA), "status": "changed"}]
            if method == "POST" and parts[3] == "merge":
                assert body["head_commit_id"] == self.ref(head)
                assert self.state[base] == "success"
                assert not body.get("force_merge") and not body.get("merge_when_checks_succeed")
                git(self.origin, "update-ref", "refs/heads/" + base, self.ref(head), self.ref(base))
                self.merges.append(base)
                pr.update(merged=True, state="closed")
                return None
        raise AssertionError((method, path, body))


class NightlyPromotionTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.origin = root / "origin.git"
        self.checkout = root / "checkout"
        subprocess.run(["git", "init", "-q", "--bare", "--initial-branch=main", str(self.origin)], check=True)
        subprocess.run(["git", "clone", "-q", str(self.origin), str(self.checkout)], check=True)
        git(self.checkout, "config", "user.name", "Portfolio fixture")
        git(self.checkout, "config", "user.email", "portfolio@example.test")
        data = self.checkout / DATA
        data.parent.mkdir(parents=True)
        data.write_bytes(OLD)
        git(self.checkout, "add", str(DATA))
        git(self.checkout, "commit", "-qm", "Production baseline")
        git(self.checkout, "push", "-q", "origin", "main")
        git(self.checkout, "checkout", "-qb", "beta")
        (self.checkout / "unfinished.txt").write_text("beta only\n")
        git(self.checkout, "add", "unfinished.txt")
        git(self.checkout, "commit", "-qm", "Unrelated beta work")
        git(self.checkout, "push", "-q", "origin", "beta")
        self.forge = Forge(self.checkout, self.origin)

    def publish(self):
        wp.publish(self.checkout, REMOTE, self.forge, DAY, NEW, timeout=0)

    def test_two_data_only_prs_on_divergent_branches(self):
        main = self.forge.ref("main")
        self.publish()
        self.assertEqual(self.forge.merges, ["beta", "main"])
        for branch in ("beta", "main"):
            self.assertEqual(git(self.origin, "show", f"{branch}:{DATA}"), NEW.decode().strip())
        self.assertEqual(git(self.origin, "diff", "--name-only", main, "main"), str(DATA))
        self.assertIn("unfinished.txt", git(self.origin, "ls-tree", "--name-only", "beta"))
        self.publish()
        self.assertEqual(len(self.forge.pulls), 2)

    def test_pending_or_failed_beta_checks_cannot_open_main_pr(self):
        for status in ("pending", "failure"):
            self.forge.state["beta"] = status
            with self.assertRaises(RuntimeError):
                self.publish()
            self.assertEqual(self.forge.merges, [])
            self.assertEqual(len(self.forge.pulls), 1)

    def test_retry_resumes_main_after_beta_merged(self):
        self.forge.state["main"] = "failure"
        with self.assertRaisesRegex(RuntimeError, "failed"):
            self.publish()
        self.assertEqual(self.forge.merges, ["beta"])
        self.forge.state["main"] = "success"
        self.publish()
        self.assertEqual(self.forge.merges, ["beta", "main"])
        self.assertEqual(len(self.forge.pulls), 2)

    def test_changed_remote_pr_head_is_rejected(self):
        self.forge.moved_head = True
        with self.assertRaisesRegex(RuntimeError, "head"):
            self.publish()
        self.assertEqual(self.forge.merges, [])


if __name__ == "__main__":
    unittest.main()
