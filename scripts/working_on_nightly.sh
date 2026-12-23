#!/usr/bin/env bash
# Run a versioned installation. Never select executable files from a Git fetch.
set -euo pipefail
umask 077
export PATH=/usr/bin:/bin
install_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
cd "$install_dir"
remote=https://gitea.home.shanekanterman.dev/KanterLabs/portfolio.git
state="$HOME/.local/state/portfolio-working-on"
checkout="$state/publisher"
mkdir -p "$state"
exec 9>"$state/portfolio.lock"
flock -n 9

output=$(mktemp -d "$state/activity-XXXXXXXX")
trap 'rm -f -- "$output/snapshot.json"; rmdir -- "$output"' EXIT
python3 -I "$install_dir/working_on_collect.py" "$output/snapshot.json"
if [[ ${1:-} == --collect-only ]]; then exit 0; fi

# Reset inherited credential helpers for this process only. The remaining
# helper accepts exactly one repository and reads a systemd credential.
: "${CREDENTIALS_DIRECTORY:?Missing publisher credentials}"
export GIT_TERMINAL_PROMPT=0 GIT_CONFIG_COUNT=4
export GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0=
export GIT_CONFIG_KEY_1=credential.useHttpPath GIT_CONFIG_VALUE_1=true
export GIT_CONFIG_KEY_2=credential.helper GIT_CONFIG_VALUE_2="!/usr/bin/python3 -I '$install_dir/working_on_credential.py'"
export GIT_CONFIG_KEY_3=http.followRedirects GIT_CONFIG_VALUE_3=false
if [[ ! -d "$checkout/.git" ]]; then
  git clone --quiet --no-checkout --branch beta "$remote" "$checkout"
fi
cd "$checkout"
python3 -I "$install_dir/working_on_publish.py" --remote-url "$remote" --snapshot "$output/snapshot.json" "$@"
