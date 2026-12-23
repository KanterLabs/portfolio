#!/usr/bin/python3
"""Run the installed collector with only its reviewed inputs and a private output."""
from pathlib import Path
import json
import os
import sys


def main(output: Path) -> None:
    install = Path(__file__).resolve().parent
    config = install / "working_on_projects.json"
    collector = install / "working_on.py"
    database = Path.home() / ".t3/userdata/statev2.sqlite"
    if not database.is_file():
        raise SystemExit("T3 activity database unavailable")
    # No inherited environment, credentials, network, checkout files or writable home.
    cmd = [
        "/usr/bin/bwrap", "--unshare-all", "--die-with-parent", "--new-session",
        "--clearenv", "--setenv", "HOME", str(Path.home()), "--setenv", "PATH", "/usr/bin",
        "--setenv", "LANG", "C.UTF-8", "--setenv", "GIT_OPTIONAL_LOCKS", "0",
        "--ro-bind", "/usr", "/usr", "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
        "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
        "--ro-bind", "/etc/localtime", "/etc/localtime",
        "--ro-bind", str(config), "/app/projects.json",
        "--ro-bind", str(collector), "/app/collector.py",
        "--ro-bind", str(database), "/data/state.sqlite",
        "--bind", str(output.parent), "/output", "--chdir", "/app",
    ]
    for suffix in ("-wal", "-shm"):
        cmd.extend(["--ro-bind-try", str(database) + suffix, "/data/state.sqlite" + suffix])
    for project in json.loads(config.read_text())["projects"]:
        metadata = Path(project["repo"]).expanduser() / ".git"
        if metadata.is_dir():
            cmd.extend(["--ro-bind", str(metadata), str(metadata)])
    cmd.extend([
        "/usr/bin/python3", "-I", "/app/collector.py",
        "--t3-db", "/data/state.sqlite", "--config", "/app/projects.json",
        "--output", "/output/" + output.name,
    ])
    os.execv(cmd[0], cmd)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve())
