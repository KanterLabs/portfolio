"""Integration checks for installed code, credential isolation and the CI gate."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
WORKFLOW = SCRIPTS.parent / ".gitea/workflows/validate.yml"


class TrustBoundaryTest(unittest.TestCase):
    def test_helper_releases_only_the_installed_repo_credential(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "portfolio-token").write_text("fixture-only")
            def query(host="gitea.home.shanekanterman.dev", repo="KanterLabs/portfolio.git",
                      protocol="https", operation="get"):
                return subprocess.check_output(
                    [sys.executable, "-I", str(SCRIPTS / "working_on_credential.py"), operation],
                    env={"CREDENTIALS_DIRECTORY": directory}, text=True, cwd=directory,
                    input=f"protocol={protocol}\nhost={host}\npath={repo}\n\n")
            self.assertIn("password=fixture-only", query())
            self.assertEqual(query(host="other.example"), "")
            self.assertEqual(query(repo="KanterLabs/portfolio-release.git"), "")
            self.assertEqual(query(protocol="http"), "")
            self.assertEqual(query(operation="store"), "")

    def test_publisher_never_runs_files_in_the_checkout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "scripts").mkdir()
            marker = root / "executed"
            for name in ("working_on", "working_on_publish", "urllib", "json"):
                (root / "scripts" / f"{name}.py").write_text("open('executed', 'w').close()")
            subprocess.run(["git", "init", "-q", directory], check=True)
            url = "https://gitea.home.shanekanterman.dev/KanterLabs/portfolio.git"
            subprocess.run(["git", "-C", directory, "remote", "add", "origin", url], check=True)
            result = subprocess.run([
                sys.executable, "-I", str(SCRIPTS / "working_on_publish.py"),
                "--remote-url", url, "--snapshot", str(root / "missing.json"),
            ], cwd=root, capture_output=True, text=True, env={"PATH": os.environ["PATH"]})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing.json", result.stderr)
            self.assertFalse(marker.exists())

    def test_ci_access_probe_is_push_only_without_checkout(self):
        workflow = WORKFLOW.read_text()
        self.assertNotIn("infra/gitea-actions-main", workflow)
        self.assertNotIn("COOLIFY_API_TOKEN", workflow)
        self.assertNotIn("RELEASE_DEPLOY_SECRET", workflow)
        job = workflow.split("\n  release-isolation:\n")[1].split("\n\n  ", 1)[0]
        self.assertIn("gitea.event_name == 'push'", job)
        self.assertIn("python3 -I", job)
        self.assertNotIn("checkout@", job)
        self.assertEqual(workflow.count("secrets.GITEA_TOKEN"), 1)
        self.assertIn("secrets.GITEA_TOKEN", job)
        self.assertIn("assert ref == 'beta'", workflow)
        self.assertIn("'--name-status', '--no-renames'", workflow)
