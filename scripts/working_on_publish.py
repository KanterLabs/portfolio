#!/usr/bin/env python3
"""Publish the nightly activity snapshot through two protected Gitea PRs."""

from __future__ import annotations

import argparse
import datetime as dt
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
        return subprocess.check_output(["git", "show", f"{revision}:{DATA}"], cwd=self.root)

    def verify_diff(self, base: str, head: str) -> None:
        if self.git("diff", "--name-status", "--no-renames", base, head) != f"M\t{DATA}":
            raise RuntimeError("Expected only a modification to the activity data file")

    def prepare(self, base: str, branch: str, title: str, data: bytes) -> str:
        ref = f"refs/heads/{branch}"
        remote_head = self.git("ls-remote", "--refs", "origin", ref)
        previous = remote_head.split()[0] if remote_head else ""
        if previous:
            if self.tip(branch) != previous:
                raise RuntimeError(f"Branch {branch} moved while fetching")
            parent = self.git("rev-parse", f"{previous}^")
            if self.git("show", "-s", "--format=%s%n%P", previous) != f"{title}\n{parent}":
                raise RuntimeError(f"Unexpected commit on {branch}")
            self.verify_diff(parent, previous)
            if parent == base and self.snapshot(previous) == data:
                return previous

        if not self.git("ls-tree", base, "--", DATA).startswith("100644 blob "):
            raise RuntimeError(f"Expected {DATA} to be a regular file")
        self.git("checkout", "--quiet", "--force", "--detach", base)
        (self.root / DATA).write_bytes(data)
        self.git("add", "--", DATA)
        self.git("commit", "--quiet", "-m", title, "--", DATA)
        head = self.git("rev-parse", "HEAD")
        self.verify_diff(base, head)
        self.git("push", "--quiet", f"--force-with-lease={ref}:{previous}", "origin", f"{head}:{ref}")
        return head


def open_pull(api: Api, branch: str, target: str, title: str) -> int:
    for page in range(1, 101):
        pulls = api("GET", f"/pulls?state=open&base_branch={target}&limit=50&page={page}", None)
        for pull in pulls:
            if pull["head"]["ref"] == branch and pull["base"]["ref"] == target:
                return pull["number"]
        if len(pulls) < 50:
            body = f"Nightly update of `{DATA}`. The publisher merges this PR after required checks pass."
            return api("POST", "/pulls", {"head": branch, "base": target, "title": title, "body": body})["number"]
    raise RuntimeError(f"Unable to search all open PRs targeting {target}")


def wait_and_merge(
    checkout: Checkout, remote: Remote, api: Api, number: int, branch: str,
    target: str, base: str, head: str, data: bytes, timeout: float,
) -> None:
    protection = api("GET", f"/branches/{target}", None)
    required = protection["status_check_contexts"]
    if not protection["protected"] or not protection["enable_status_check"] or not required:
        raise RuntimeError(f"Required checks are missing for {target}")
    repository = f"{remote.owner}/{remote.repo}".casefold()
    pull_path = f"/pulls/{number}"
    deadline = time.monotonic() + timeout

    while True:
        pull = api("GET", pull_path, None)
        if (pull["head"]["sha"] != head or pull["head"]["ref"] != branch
                or pull["head"]["repo"]["full_name"].casefold() != repository
                or pull["base"]["ref"] != target):
            raise RuntimeError(f"Unexpected head or target for PR #{number}")
        if pull["merged"]:
            return
        if pull["state"] != "open" or pull["base"]["sha"] != base:
            raise RuntimeError(f"PR #{number} closed or {target} moved. Retry from its new tip.")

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
            if target == "main" and checkout.snapshot(checkout.tip("beta")) != data:
                raise RuntimeError("Beta activity changed while the production PR was validating")
            try:
                api("POST", f"{pull_path}/merge", {
                    "do": "merge", "head_commit_id": head, "delete_branch_after_merge": False,
                })
            except urllib.error.HTTPError as error:
                if error.code != 405:  # Gitea can still be refreshing check/merge state.
                    raise
                error.close()
            else:
                if api("GET", pull_path, None)["merged"]:
                    return

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            detail = ", ".join(pending) if pending else "Gitea merge readiness"
            raise RuntimeError(f"Timed out waiting for PR #{number}: {detail}")
        time.sleep(min(CHECK_INTERVAL, remaining))


def publish(
    root: Path, remote: Remote, api: Api, day: dt.date, data: bytes,
    *, timeout: float = CHECK_TIMEOUT,
) -> None:
    checkout = Checkout(root)
    beta = checkout.tip("beta")
    staged = checkout.snapshot(beta)
    if json.loads(staged)["refreshedOn"] == str(day):
        data = staged  # Resume with the exact snapshot beta already accepted today.

    for target in ("beta", "main"):
        base = beta if target == "beta" else checkout.tip(target)
        if checkout.snapshot(base) == data:
            print(f"working-on: {target} already has the activity snapshot", flush=True)
            continue
        branch = f"automation/working-on/{target}/{day}"
        title = f"chore(working-on): publish {day} to {target}"
        head = checkout.prepare(base, branch, title, data)
        number = open_pull(api, branch, target, title)
        print(f"working-on: {target} PR #{number} at {head[:12]}", flush=True)
        wait_and_merge(checkout, remote, api, number, branch, target, base, head, data, timeout)
        if checkout.snapshot(checkout.tip(target)) != data:
            raise RuntimeError(f"{target} does not contain the activity snapshot after PR #{number}")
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
