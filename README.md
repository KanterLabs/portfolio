# Shane Kanterman Portfolio

Static Astro portfolio plus the deployment configuration and documentation for
its Coolify-hosted production site and private beta environment.

## Repository Structure

- `site/`: Astro application, case studies, tests, and public assets
- `chat-worker/`: Cloudflare Worker for the Luna-backed portfolio assistant
- `chat-content/`: reviewed public facts and chatbot scope cases
- `infrastructure/kantercloud/`: OVH-origin Nginx, TLS, firewall, SSH, and release configuration
- `infrastructure/homelab/`: homelab-origin Nginx, firewall, SSH, and origin settings
- `infrastructure/archive/gcp/`: retired two-origin GCP design retained as migration history
- `docs/`: current architecture and recovery checklist
- `.gitea/workflows/validate.yml`: validation before the separate protected release

## Local Development

Use Node.js 22.23.4 or newer; CI and the Docker build pin 22.23.4 to meet
Astro's runtime requirement.

```sh
cd site
npm ci
npm run dev
```

Build and test:

```sh
npm run build
npx playwright install chromium
npm run test:e2e
```

## Production

Gitea is the source of truth. Pull requests run on disposable validation
VMs. A separate job on pushes to protected branches checks release API
isolation without a source checkout. The release coordinator requires a
successful push run on the current revision and a matching mirror before
deploying. The release repository holds deployment credentials.

Cloudflare routes public site traffic to the two production Coolify origins.
The production chat Worker is deployed separately. See
[the Worker runbook](docs/chatbot.md) for quotas, retention and rollback.

## Beta and promotion

Feature branches merge into protected `beta`. Coolify builds the exact
accepted commit for the private beta site. A pull request from `beta` to
`main` runs the suite again. After merge, the release process publishes
the production image and deploys the same digest to both origins in order.
The only other accepted production path is the verified activity data update.

The production Cloudflare Worker and shared D1 database remain
production-only; beta builds validate Worker code but do not create a public
beta Worker.

The Dev user timer refreshes the homepage activity every night at 23:45 local
time, with up to five minutes of jitter. Each update gets a dated PR that
changes only `site/src/data/working-on.json`. The publisher merges through
required checks on beta, then opens a separate PR on the current main tip
with the exact same file. A failed check stops the run. Restarting the service
on the same day can resume a partial publication.

The timer executes an installed release of the [nightly publisher](docs/working-on.md).
Inspect its runs with `journalctl --user -u portfolio-working-on.service`.
