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
import urllib.error
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import working_on_publish as wp  # noqa: E402


DATA = Path("site/src/data/working-on.json")
DAY = dt.date(2026, 12, 11)
OLD = b'{"refreshedOn":"2026-11-25"}\n'
NEW = b'{"refreshedOn":"2026-12-11"}\n'
EDIT = b'{"refreshedOn":"2026-12-11","reviewed":true}\n'
NEXT = b'{"refreshedOn":"2026-12-12"}\n'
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
            query = parse_qs(urlsplit(path).query)
            state = query["state"][0]
            pulls = [pr for pr in self.pulls.values() if state in ("all", pr["state"])]
            limit = int(query["limit"][0])
            offset = (int(query["page"][0]) - 1) * limit
            return pulls[offset:offset + limit]
        if method == "POST" and path == "/pulls":
            base, head = body["base"], body["head"]
            number = len(self.pulls) + 1
            self.pulls[number] = {
                "number": number, "state": "open", "merged": False,
                "head": {"ref": head, "sha": self.ref(head),
                         "repo": {"full_name": "KanterLabs/portfolio"}},
                "base": {"ref": base, "sha": self.ref(base),
                         "repo": {"full_name": "KanterLabs/portfolio"}},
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

    def publish(self, *, api=None, data=NEW, timeout=0):
        wp.publish(self.checkout, REMOTE, api or self.forge, DAY, data, timeout=timeout)

    def pending_beta(self):
        self.forge.state["beta"] = "pending"
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            self.publish()
        self.forge.state["beta"] = "success"
        return self.forge.pulls[1]["head"]["ref"]

    def edit(self, branch, data, *, amend=False):
        git(self.checkout, "checkout", "-q", "--detach", self.forge.ref(branch))
        (self.checkout / DATA).write_bytes(data)
        args = ("--amend", "--no-edit") if amend else ("-m", "Reviewed snapshot")
        git(self.checkout, "commit", "-qa", *args)
        git(self.checkout, "push", "-q", "origin", f"+HEAD:refs/heads/{branch}")
        return self.forge.ref(branch)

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

    def test_timeout_then_same_snapshot_reuses_the_exact_open_pr(self):
        branch = self.pending_beta()
        head = self.forge.ref(branch)
        self.publish()
        self.assertEqual(self.forge.ref(branch), head)
        self.assertEqual(self.forge.merges, ["beta", "main"])
        self.assertEqual(len(self.forge.pulls), 2)

    def test_regeneration_and_review_edits_never_replace_an_existing_head(self):
        branch = self.pending_beta()
        original = self.forge.ref(branch)
        with self.assertRaises(RuntimeError):
            self.publish(data=EDIT)
        self.assertEqual(self.forge.ref(branch), original)
        reviewed = self.edit(branch, EDIT, amend=True)  # Same title, parent and file.
        self.forge.pulls[1]["head"]["sha"] = reviewed
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(self.forge.ref(branch), reviewed)
        self.assertEqual(self.forge.merges, [])

    def test_changed_base_never_rebases_the_reviewed_head(self):
        branch = self.pending_beta()
        head = self.forge.ref(branch)
        self.edit("beta", b'{"refreshedOn":"2026-12-10"}\n')
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(self.forge.ref(branch), head)
        self.assertEqual(self.forge.merges, [])

    def test_closed_unmerged_pr_is_not_recreated_even_after_branch_deletion(self):
        branch = self.pending_beta()
        self.forge.pulls[1]["state"] = "closed"
        self.forge.pulls[1]["head"].update(ref="refs/pull/1/head", label=branch)
        git(self.origin, "update-ref", "-d", "refs/heads/" + branch)
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(git(self.origin, "for-each-ref", "refs/heads/" + branch), "")
        self.assertEqual(len(self.forge.pulls), 1)
        self.assertEqual(self.forge.merges, [])

    def test_lost_create_with_no_visible_pr_does_not_adopt_an_orphan_on_retry(self):
        attempts = []

        def lost(method, path, body):
            if method == "POST":
                attempts.append(path)
                raise TimeoutError()
            return self.forge(method, path, body)

        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.publish(api=lost)
        self.assertEqual(attempts, ["/pulls"])
        self.assertEqual(self.forge.pulls, {})

    def test_lost_success_responses_are_reconciled_without_duplicate_posts(self):
        attempts = []

        def lost(method, path, body):
            result = self.forge(method, path, body)
            if method == "POST":
                attempts.append(path)
                if path == "/pulls":
                    raise urllib.error.URLError("reply lost")
                raise TimeoutError()
            return result

        self.publish(api=lost)
        self.publish(api=lost)
        self.assertEqual(attempts, ["/pulls", "/pulls/1/merge", "/pulls", "/pulls/2/merge"])
        self.assertEqual(self.forge.merges, ["beta", "main"])

    def test_uncertain_merge_is_not_replayed_even_after_restart(self):
        requests = []

        def uncertain(method, path, body):
            if method == "POST" and path.endswith("/merge"):
                requests.append((method, path, body))
                raise urllib.error.HTTPError("", 504, "", {}, None)
            return self.forge(method, path, body)

        with mock.patch.object(wp, "time") as clock:
            clock.monotonic.side_effect = range(30)
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    self.publish(api=uncertain, timeout=5)
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.forge.merges, [])
        self.assertEqual(len(self.forge.pulls), 1)
        self.forge(*requests[0])  # The server finishes the first request later.
        self.publish(data=EDIT)
        self.assertEqual(self.forge.merges, ["beta", "main"])

    def test_git_can_advance_before_receipt_without_another_merge(self):
        remaining = 2
        attempts = []

        def delayed(method, path, body):
            nonlocal remaining
            result = self.forge(method, path, body)
            if path == "/pulls/1/merge":
                attempts.append(path)
                raise TimeoutError()
            if path == "/pulls/1" and result["merged"] and remaining:
                remaining -= 1
                return dict(result, state="open", merged=False)
            return result

        with mock.patch.object(wp, "time") as clock:
            clock.monotonic.side_effect = range(30)
            self.publish(api=delayed, timeout=10)
        self.assertEqual(attempts, ["/pulls/1/merge"])
        self.assertEqual(remaining, 0)
        self.assertEqual(self.forge.merges, ["beta", "main"])

    def test_shifted_page_does_not_turn_one_pr_into_two(self):
        self.pending_beta()

        def shifted(method, path, body):
            if path.startswith("/pulls?") and "page=2" in path:
                return [self.forge.pulls[1]]
            return self.forge(method, path, body)

        self.publish(api=shifted)
        self.assertEqual(self.forge.merges, ["beta", "main"])

    def test_explicit_405_can_retry_after_rechecking(self):
        attempts = []

        def refreshing(method, path, body):
            if method == "POST" and path == "/pulls/1/merge":
                attempts.append(path)
                if len(attempts) == 1:
                    raise urllib.error.HTTPError("", 405, "", {}, None)
            return self.forge(method, path, body)

        with mock.patch.object(wp, "time") as clock:
            clock.monotonic.side_effect = range(30)
            self.publish(api=refreshing, timeout=10)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.forge.merges, ["beta", "main"])

    def test_closed_during_file_check_never_receives_a_merge_request(self):
        def close(method, path, body):
            result = self.forge(method, path, body)
            if "/files?" in path:
                self.forge.pulls[1]["state"] = "closed"
            return result

        with self.assertRaises(RuntimeError):
            self.publish(api=close)
        self.assertEqual(self.forge.merges, [])

    def test_wrong_repository_in_merge_confirmation_blocks_promotion(self):
        def changed(method, path, body):
            result = self.forge(method, path, body)
            if path == "/pulls/1/merge":
                self.forge.pulls[1]["head"]["repo"]["full_name"] = "other/portfolio"
            return result

        with self.assertRaises(RuntimeError):
            self.publish(api=changed)
        self.assertEqual(self.forge.merges, ["beta"])

    def test_previous_day_cannot_replace_a_newer_snapshot(self):
        with self.assertRaises(RuntimeError):
            self.publish(data=NEXT)
        newer = self.edit("beta", NEXT)
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(self.forge.ref("beta"), newer)
        self.assertEqual(self.forge.pulls, {})

    def test_regenerated_rerun_uses_only_the_protected_beta_bytes(self):
        self.forge.state["main"] = "pending"
        with self.assertRaisesRegex(RuntimeError, "Timed out"):
            self.publish()
        self.forge.state["main"] = "success"
        self.publish(data=EDIT)
        self.publish(data=EDIT)
        self.assertEqual(self.forge.merges, ["beta", "main"])
        self.assertEqual(git(self.origin, "show", f"main:{DATA}"), NEW.decode().strip())

    def test_expired_wait_cannot_merge_late_green_checks(self):
        with mock.patch.object(wp, "time") as clock:
            clock.monotonic.side_effect = (0, 5, 6, 7, 8)
            with self.assertRaisesRegex(RuntimeError, "Timed out"):
                self.publish(timeout=5)
        self.assertEqual(self.forge.merges, [])

    def test_same_day_reviewed_main_is_not_replaced(self):
        self.edit("beta", NEW)
        reviewed = self.edit("main", EDIT)
        with self.assertRaises(RuntimeError):
            self.publish()
        self.assertEqual(self.forge.ref("main"), reviewed)
        self.assertEqual(self.forge.pulls, {})


if __name__ == "__main__":
    unittest.main()
