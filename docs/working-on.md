# Nightly homepage activity

The service runs a versioned, operator-installed copy of the collector,
project list and publisher. It never sources scripts from a fetched branch.
A beta merge alone cannot upgrade these executables.

## Installation

Use an independently reviewed commit. Place these files together in a new
private release directory under `~/.local/libexec/portfolio-working-on/`.

- `scripts/working_on_nightly.sh`
- `scripts/working_on_collect.py`, `scripts/working_on.py` and `scripts/working_on_projects.json`
- `scripts/working_on_publish.py` and `scripts/working_on_credential.py`

The collector requires Linux, bubblewrap, Python 3, Git and read-only access
to the T3 database and approved projects' Git metadata. The launcher mounts
only the needed inputs in a separate namespace with no network or inherited
credentials. It removes the private output after publication. Run
`working_on_nightly.sh --collect-only` for a local smoke check.

Use the restricted `portfolio-activity-publisher` identity with repository
write access only to this project and repository and issue token scopes.
No administrator or release access is needed. Keep protected branch checks
enabled and direct pushes disabled. The publisher reads the check list
from the branch API. Its Git helper accepts only the exact canonical remote.

Provision the token through a secure input pipe to
`systemd-creds encrypt --user --name=portfolio-token - ~/.config/portfolio-working-on/portfolio-token.cred`
with a private parent directory and mode 0600. Keep credentials out of the
checkout and command arguments. Install the service and timer from
`scripts/systemd/` under `~/.config/systemd/user/`.

## Verification and rollback

Check the candidate under the user manager with the encrypted credential,
substituting the release directory for `$release`.

```sh
systemd-run --user --wait --pipe --collect \
  -p NoNewPrivileges=yes -p UMask=0077 \
  -p "LoadCredentialEncrypted=portfolio-token:$HOME/.config/portfolio-working-on/portfolio-token.cred" \
  /bin/bash "$release/working_on_nightly.sh" --check
```

This collects data and checks both protected branches without pushing,
opening a PR or merging. Switch the `current` symlink atomically to the
verified release. Run `systemctl --user daemon-reload` and enable the timer
with `systemctl --user enable --now portfolio-working-on.timer`. Confirm its
next trigger and inspect the next run in the user journal. For rollback,
point `current` at the last reviewed installed release and repeat the check.
If no safe release exists, stop the timer until a replacement is ready.

## Recovery after an interrupted publication

Keep the launcher lock, protected checks and beta-to-main order in place.
The launcher collects a new snapshot on every run. A retry for the same
date uses the exact data already accepted on beta. Before that acceptance,
a different snapshot, a changed base or an edited branch stops publication
for review. Keep the reviewed branch intact.

Before requesting a merge the publisher records only the PR number and head
commit in `~/.local/state/portfolio-working-on/working-on-<target>-<date>.pending`.
The target is `beta` or `main`. The date is the original snapshot's local
calendar date. A stopped process can leave this file even if the request
never reached the forge.

- **Unconfirmed merge.** Check the exact PR, head, protected target and
  activity data. Once the merge is visible, a retry for the same date checks
  the PR and Git history, clears the record and resumes. While the outcome
  is unknown, keep the record. Clear it manually only after confirming the
  PR remains unmerged and the original request can no longer complete.
- **Invalid record.** Inspect the dated PR, target history and snapshot
  before any removal. If the outcome remains unclear, leave the record in
  place and reconcile the run with the repository operator.
- **Branch without a PR.** A push can succeed before a create request or its
  reply is lost. Check open and closed PRs, the branch parent and the exact
  diff. An exact open PR can resume on a retry. Reconcile any remaining
  orphan manually. Never force-push over an edit or recreate a closed PR.

Later dates use separate branches and records. They do not retry an earlier
date or clear its records. Review outstanding records before rolling back to
a publisher that cannot recognize them.
