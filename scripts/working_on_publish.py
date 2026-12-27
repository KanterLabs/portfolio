#!/usr/bin/env python3
"""Publish the nightly activity snapshot through two protected Gitea PRs."""

from __future__ import annotations

import argparse
import datetime as dt
import http.client
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REMOTE_URL = re.compile(r"^https://(?P<host>[^/]+)/(?P<owner>[^/]+)/(?P<repo>[^/]+?)(?:\.git)?/?$")


@dataclass(frozen=True)
class Remote:
    host: str
    owner: str
    repo: str


def parse_remote(url: str) -> Remote:
    match = REMOTE_URL.match(url)
    if not match:
        raise ValueError(f"not an https Gitea remote: {url}")
    return Remote(match["host"], match["owner"], match["repo"])


class NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


Api = Callable[[str, str, "dict[str, Any] | None"], Any]


def gitea_api(remote: Remote, token: str) -> Api:
    base = f"https://{remote.host}/api/v1/repos/{remote.owner}/{remote.repo}"

    opener = urllib.request.build_opener(NoRedirects())

    def call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": f"token {token}", "Content-Type": "application/json"},
        )
        with opener.open(request, timeout=30) as response:
            raw = response.read()
        return json.loads(raw) if raw else None

    return call


DATA = "site/src/data/working-on.json"
CHECK_TIMEOUT = 90 * 60
CHECK_INTERVAL = 15


@dataclass(frozen=True)
class Checkout:
    root: Path

    def git(self, *args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def tip(self, branch: str) -> str:
        self.git("fetch", "--quiet", "--no-tags", "origin", f"refs/heads/{branch}")
        return self.git("rev-parse", "FETCH_HEAD")

    def snapshot(self, revision: str) -> bytes:
        if not self.git("ls-tree", revision, "--", DATA).startswith("100644 blob "):
            raise RuntimeError(f"Expected {DATA} to be a regular file")
        return subprocess.check_output(["git", "show", f"{revision}:{DATA}"], cwd=self.root)

    def verify_diff(self, base: str, head: str, data: bytes) -> None:
        if (self.git("diff", "--name-status", "--no-renames", base, head) != f"M\t{DATA}"
                or self.snapshot(head) != data):
            raise RuntimeError("Expected only the exact activity snapshot")

    def verify_merge(self, tip: str, head: str, data: bytes) -> None:
        if (self.git("merge-base", head, tip) != head or self.snapshot(head) != data
                or self.snapshot(tip) != data):
            raise RuntimeError("Cannot confirm the merged activity snapshot")

    def verify_tips(self, target: str, base: str, branch: str, head: str, data: bytes) -> None:
        expected = {f"refs/heads/{target}": base, f"refs/heads/{branch}": head}
        if target == "main":
            beta = self.tip("beta")
            if self.snapshot(beta) != data:
                raise RuntimeError("Beta activity changed during promotion")
            expected["refs/heads/beta"] = beta
        tips = self.git("ls-remote", "--refs", "origin", *expected)
        if {ref: sha for sha, ref in map(str.split, tips.splitlines())} != expected:
            raise RuntimeError(f"Head or base moved for {branch}")

    def prepare(self, target: str, base: str, branch: str, title: str, data: bytes, expected: str) -> str:
        ref = f"refs/heads/{branch}"
        remote_head = self.git("ls-remote", "--refs", "origin", ref)
        previous = remote_head.split()[0] if remote_head else ""
        if previous != expected:
            raise RuntimeError(f"Unexpected or missing PR head on {branch}")
        if previous:
            if self.tip(branch) != previous:
                raise RuntimeError(f"Branch {branch} moved while fetching")
            if self.git("show", "-s", "--format=%P%n%B", previous) != f"{base}\n{title}":
                raise RuntimeError(f"Unexpected commit on {branch}")
            self.verify_diff(base, previous, data)
            return previous

        self.git("checkout", "--quiet", "--force", "--detach", base)
        (self.root / DATA).write_bytes(data)
        self.git("add", "--", DATA)
        self.git("commit", "--quiet", "-m", title, "--", DATA)
        head = self.git("rev-parse", "HEAD")
        self.verify_diff(base, head, data)
        if self.tip(target) != base:
            raise RuntimeError(f"{target} moved before publication")
        # An empty lease permits creation only. Never update a branch under review.
        self.git("push", "--quiet", f"--force-with-lease={ref}:", "origin", f"{head}:{ref}")
        return head


def matches_branch(pull: dict, branch: str) -> bool:
    head = pull["head"]
    # Some deleted heads retain the original name only in their label.
    return head["ref"] == branch or (
        head["ref"] == f"refs/pull/{pull['number']}/head"
        and (head.get("label") or "").split(":")[-1] == branch
    )


def find_pull(api: Api, branch: str, target: str) -> dict | None:
    """A missing branch may still have a closed PR. Never recreate one."""
    found = None
    for page in range(1, 101):
        pulls = api("GET", f"/pulls?state=all&limit=50&page={page}", None)
        if pulls == []:
            return found
        for pull in pulls:
            if not matches_branch(pull, branch):
                continue
            if (pull["base"]["ref"] != target or pull["state"] != "open"
                    or (found and (pull["number"], pull["head"]["sha"]) != (found["number"], found["head"]["sha"]))
                    or pull["merged"] is not False or not pull["head"]["sha"]):
                raise RuntimeError(f"Closed or unexpected PR history on {branch}")
            found = pull
    raise RuntimeError(f"Incomplete PR history for {branch}")


def post_once(api: Api, path: str, body: dict) -> Any:
    """A lost reply can mean success. Reconcile by reading, never by replaying."""
    try:
        return api("POST", path, body)
    except urllib.error.HTTPError as error:
        if error.code < 500 and error.code != 408:
            raise
        error.close()
    except (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException,
            json.JSONDecodeError, UnicodeDecodeError):
        pass
    return None


def read_pull(api: Api, remote: Remote, number: int, target: str, branch: str, head: str) -> dict:
    repository = f"{remote.owner}/{remote.repo}".casefold()
    pull = api("GET", f"/pulls/{number}", None)
    if (pull["number"] != number or pull["head"]["sha"] != head or not matches_branch(pull, branch)
            or pull["head"]["repo"]["full_name"].casefold() != repository
            or pull["base"]["repo"]["full_name"].casefold() != repository
            or pull["base"]["ref"] != target):
        raise RuntimeError(f"Unexpected head or target for PR #{number}")
    return pull


def wait_and_merge(
    checkout: Checkout, remote: Remote, api: Api, number: int, branch: str,
    target: str, base: str, head: str, data: bytes, timeout: float, receipt: Path,
) -> None:
    protection = api("GET", f"/branches/{target}", None)
    required = protection["status_check_contexts"]
    if not protection["protected"] or not protection["enable_status_check"] or not required:
        raise RuntimeError(f"Required checks are missing for {target}")
    pull_path = f"/pulls/{number}"
    deadline = time.monotonic() + timeout

    def merged(submitted: bool = False) -> bool:
        pull = read_pull(api, remote, number, target, branch, head)
        if pull["merged"] is True and pull["state"] == "closed":
            return True
        if pull["merged"] is not False or pull["state"] != "open":
            raise RuntimeError(f"PR #{number} closed")
        if pull["base"]["sha"] != base:
            if not submitted:
                raise RuntimeError(f"{target} moved for PR #{number}")
            # Git can advance before the forge updates the PR's merged flag.
            checkout.verify_merge(checkout.tip(target), head, data)
        return False

    def pause(detail: str) -> None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"Timed out waiting for PR #{number}: {detail}")
        time.sleep(min(CHECK_INTERVAL, remaining))

    while not merged():
        statuses = api("GET", f"/commits/{head}/status", None)["statuses"]
        by_context = {status["context"]: status["status"] for status in reversed(statuses)}
        failed = [name for name in required if by_context.get(name) in {"error", "failure", "cancelled"}]
        if failed:
            raise RuntimeError(f"PR #{number} failed required checks: {', '.join(failed)}")
        pending = [name for name in required if by_context.get(name) != "success"]
        if not pending:
            files = api("GET", f"{pull_path}/files?limit=2", None)
            if [(file["filename"], file["status"]) for file in files] != [(DATA, "changed")]:
                raise RuntimeError(f"PR #{number} must modify only {DATA}")
            if merged():
                return
            checkout.verify_tips(target, base, branch, head, data)
            if timeout > 0 and time.monotonic() >= deadline:
                raise RuntimeError(f"Timed out validating PR #{number}")
            # The launcher serializes runs. Record intent outside the fetched tree
            # before sending, so even a restart cannot blindly replay the merge.
            with receipt.open("x") as stream:
                stream.write(f"{number} {head}\n")
                stream.flush()
                os.fsync(stream.fileno())
            try:
                post_once(api, f"{pull_path}/merge", {
                    "do": "merge", "head_commit_id": head, "delete_branch_after_merge": False,
                })
            except urllib.error.HTTPError as error:
                receipt.unlink()  # post_once propagates only explicit rejections.
                if error.code != 405:  # Gitea can still be refreshing check/merge state.
                    raise
                error.close()
            else:
                while not merged(submitted=True):
                    pause("merge confirmation")
                return
        pause(", ".join(pending) or "Gitea merge readiness")


def publish(
    root: Path, remote: Remote, api: Api, day: dt.date, data: bytes,
    *, timeout: float = CHECK_TIMEOUT,
) -> None:
    checkout = Checkout(root)
    if json.loads(data)["refreshedOn"] != str(day):
        raise RuntimeError("Unexpected activity snapshot date")
    for target in ("beta", "main"):
        base = checkout.tip(target)
        staged = checkout.snapshot(base)
        branch = f"automation/working-on/{target}/{day}"
        if target == "beta" and json.loads(staged)["refreshedOn"] == str(day):
            data = staged  # Always resume from the exact bytes accepted by protected beta.
        receipt = root.parent / f"working-on-{target}-{day}.pending"
        if receipt.exists():
            saved = re.fullmatch(r"(\d+) ([a-f0-9]{40})\n", receipt.read_text())
            if not saved:
                raise RuntimeError(f"Invalid merge record for {branch}")
            pull = read_pull(api, remote, int(saved[1]), target, branch, saved[2])
            if pull["merged"] is not True or pull["state"] != "closed":
                raise RuntimeError(f"Unconfirmed merge of PR #{saved[1]}. Reconcile before retrying.")
            checkout.verify_merge(base, saved[2], data)
            receipt.unlink()
        if staged == data:
            print(f"working-on: {target} already has the activity snapshot", flush=True)
            continue
        if dt.date.fromisoformat(json.loads(staged)["refreshedOn"]) >= day:
            raise RuntimeError(f"Conflicting or newer snapshot on {target}")
        title = f"chore(working-on): publish {day} to {target}"
        pull = find_pull(api, branch, target)
        head = checkout.prepare(target, base, branch, title, data, pull["head"]["sha"] if pull else "")
        if not pull:
            checkout.verify_tips(target, base, branch, head, data)
            body = f"Nightly update of `{DATA}`. The publisher merges this PR after required checks pass."
            pull = post_once(api, "/pulls", {"head": branch, "base": target, "title": title, "body": body})
            if not pull:
                pull = find_pull(api, branch, target)
                if not pull:
                    raise RuntimeError(f"Cannot confirm PR creation for {branch}")
        number = pull["number"]
        print(f"working-on: {target} PR #{number} at {head[:12]}", flush=True)
        wait_and_merge(checkout, remote, api, number, branch, target, base, head, data, timeout, receipt)
        checkout.verify_merge(checkout.tip(target), head, data)
        receipt.unlink(missing_ok=True)
        print(f"working-on: {target} PR #{number} merged", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--remote-url", required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="Verify the installation without pushing or merging")
    parser.add_argument("--today", type=dt.date.fromisoformat, default=dt.date.today())
    args = parser.parse_args(argv)

    remote = parse_remote(args.remote_url)
    if remote != Remote("gitea.home.shanekanterman.dev", "KanterLabs", "portfolio"):
        raise RuntimeError("Unexpected publisher repository")
    root = Path.cwd()
    checkout = Checkout(root)
    for options in ((), ("--push",)):
        if parse_remote(checkout.git("remote", "get-url", *options, "origin")) != remote:
            raise RuntimeError("The refresh checkout's origin differs from the configured remote")
    data = args.snapshot.read_bytes()
    if json.loads(data)["refreshedOn"] != str(args.today):
        raise RuntimeError("Unexpected activity snapshot date")
    token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "portfolio-token").read_text().strip()
    api = gitea_api(remote, token)
    try:
        if args.check:
            for target in ("beta", "main"):
                info = api("GET", f"/branches/{target}", None)
                if (not info["protected"] or not info["enable_status_check"] or not info["status_check_contexts"]
                        or not info["user_can_merge"] or info["user_can_push"]):
                    raise RuntimeError(f"Unexpected permissions or protection for {target}")
                checkout.snapshot(checkout.tip(target))
            print("working-on: verified snapshot, Git, API and protected targets without publishing")
            return 0
        publish(root, remote, api, args.today, data)
    except (RuntimeError, urllib.error.URLError, subprocess.CalledProcessError) as error:
        print(f"working-on: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
