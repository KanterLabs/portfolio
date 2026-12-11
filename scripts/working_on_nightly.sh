#!/usr/bin/env bash
# Generate one activity snapshot on Dev and publish it through beta, then main.
set -euo pipefail

remote=${WORKING_ON_REMOTE:-https://gitea.home.shanekanterman.dev/KanterLabs/portfolio.git}
checkout=${WORKING_ON_CHECKOUT:-$HOME/.local/state/portfolio-working-on/portfolio}

mkdir -p "$(dirname "$checkout")"
exec 9>"$checkout.lock"
flock -n 9

if [ ! -d "$checkout/.git" ]; then
  git clone --quiet --branch beta "$remote" "$checkout"
fi
cd "$checkout"
if [ "$(git remote get-url origin)" != "$remote" ] || [ "$(git remote get-url --push origin)" != "$remote" ]; then
  echo "working-on: the refresh checkout has an unexpected origin" >&2
  exit 1
fi
git fetch --quiet --no-tags origin refs/heads/beta
git checkout --quiet --force --detach FETCH_HEAD
exec python3 scripts/working_on_publish.py --remote-url "$remote" "$@"
