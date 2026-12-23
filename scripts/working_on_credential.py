#!/usr/bin/python3
"""Non-persistent Git credential helper for the installed Portfolio publisher."""
import os
import sys
from pathlib import Path


if __name__ == "__main__" and sys.argv[1:] == ["get"]:
    fields = dict(line.rstrip("\n").split("=", 1) for line in sys.stdin if "=" in line)
    if (fields.get("protocol") == "https"
            and fields.get("host") == "gitea.home.shanekanterman.dev"
            and fields.get("path") == "KanterLabs/portfolio.git"):
        token = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "portfolio-token").read_text().strip()
        print("username=portfolio-activity-publisher")
        print("password=" + token)
