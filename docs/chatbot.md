# Portfolio Chatbot

The portfolio chatbot is production-only and runs as two independently
deployed pieces:

```text
Astro widget on shanekanterman.dev
   |
   | POST /api/chat
   v
Cloudflare Worker (portfolio-chat)
   |\
   | \-- D1 (portfolio-chat-history)
   |
   \---- OpenAI Responses API → gpt-5.6-luna
```

The Worker route intercepts only `shanekanterman.dev/api/chat*`; every other
request continues through Cloudflare Tunnel to the Coolify application’s Nginx container. The site is public, so
the Worker is the application boundary in front of the model. The Tailnet-only
candidate validates Worker code but does not publish a beta Worker or expose a
candidate chat API.

## One-time OpenAI setup

Each Worker is intentionally deployable before its model credential exists.
Until the credential is configured, `/api/chat/health` reports
`configured: false` and chat requests fail closed without exposing details.

1. Open Cloudflare **Workers & Pages**.
2. Select the **portfolio-chat** Worker.
3. Open **Settings → Variables and Secrets**.
4. Add `OPENAI_API_KEY` as a **Secret**.
5. Deploy the new Worker version.

Do not add the OpenAI key to GitHub, the Astro build, Wrangler variables, or a
checked-in `.env` file.

After setting the secret, open `/api/chat/health` on the production hostname
and confirm that `configured` is `true`. Then open the **Ask about Shane**
widget and ask a question such as "Tell me about Helm."

## Admission and chat history

The production Worker requires Cloudflare's client IP header, a rate-limit
binding and the existing D1 database. It reads at most 16 KiB into its
request buffer. The edge allows six attempts per client per minute at each
Cloudflare location. The application does not log the IP. The client-provided
visitor ID is used only as the model safety identifier.

A single conditional insert at the D1 primary reserves one of 12 slots per
rolling minute and 200 per rolling 24 hours across all clients. This happens
before the model call. Accepted requests count even when the model fails or
the client disconnects. A full window returns HTTP 429 without inserting a
row. Unavailable admission controls return HTTP 503. The request ceiling
bounds model calls. It is not a dollar-denominated spending limit.

Each accepted exchange can store its question, response, page path, public
sources, environment, model, knowledge version, outcome and timing. New rows
leave the existing visitor ID blank and the request history empty. Finalizing
the response remains best effort. The widget checks the deployed Worker's
retention policy when opened so independent rollouts keep the notice accurate.

An hourly trigger at minute 17 records its first run once, then expires
records older than 30 days. Existing transcripts receive 30 full days from
that first run before any deletion. Retries and later deployments do not reset
the grace period. Before rollout, verify the production binding, recovery
bookmark, database integrity and previous Worker version. Migration 0002 adds
an index and a singleton policy table, leaving old records and columns intact.
After deployment check the rate binding, trigger, first activation timestamp
and aggregate counts. A Worker rollback keeps the D1 changes and pauses cleanup
if the earlier version has no scheduler.

The one-time resource setup is:

```sh
cd chat-worker
npx wrangler login
npx wrangler d1 create portfolio-chat-history --binding CHAT_HISTORY
```

Add the returned database name and UUID as the `CHAT_HISTORY` D1 binding for
`env.production` in `wrangler.toml`, then apply the migration:

```sh
npm run d1:migrate:production
```

The production-provider release procedure applies pending migrations before
deploying the Worker. To check history without printing message content:

```sh
npx wrangler d1 execute CHAT_HISTORY --remote --env production --command \
  "SELECT COUNT(*) AS exchanges, MIN(started_at) AS oldest, MAX(started_at) AS newest FROM chat_exchanges"
```

## Knowledge boundary

`chat-content/knowledge.json` is the sole approved factual source. It contains
manually reviewed professional facts and allowlisted portfolio routes. The
Worker does not crawl the repository, parse the PDF resume, browse the web, or
load infrastructure configuration.

When updating public portfolio facts:

1. Edit the visible page or case study and commit it. The audit derives
   staleness from git history, so uncommitted edits are invisible to it.
2. For a new page run `npm run knowledge:generate -- <path.mdx>`; for a
   changed page run `npm run knowledge:review -- <entryId…>`. Both require
   `OPENAI_API_KEY` and only print a proposal; review exits non-zero when an
   entry is contradicted by its source. Apply the proposal by hand to
   `chat-content/knowledge.json`.
3. Update `lastReviewed` on every touched entry and bump `version` in
   `chat-content/knowledge.json`. The version now lives only there;
   `/api/chat/health` reports it after the next Worker deploy. There is no
   `wrangler.toml` `KNOWLEDGE_VERSION` var anymore.
4. Run `npm run knowledge:audit` until it is clean. CI runs the same audit in
   the chat-worker validation job and blocks merges on it.
5. Update scope cases in `chat-content/prompt-scope.md` (manual, not
   enforced), then run the Worker and browser test suites.

A case study can set `draft: true` in its frontmatter. A draft page is not
built and not listed, it is exempt from knowledge-coverage checks, and the
audit rejects any knowledge entry that sources it. Drafting the featured
project or the experience entry fails the homepage build, which expects both
to exist.

## Local validation

```sh
cd chat-worker
npm ci
npm run typecheck
npm test
npm run d1:migrate:local
npm run deploy:dry-run

cd ../site
npm ci
npm run test:e2e
```

Browser tests always build with `PUBLIC_CHAT_ENABLED=true` and mock the Worker;
they never call OpenAI. Deployment builds also set that flag so the widget
renders in every environment.

The development toolchain pins Miniflare's Undici dependency to `7.30.1` to
address [GHSA-xjj6-f33q-929c](https://github.com/advisories/GHSA-xjj6-f33q-929c)
and the related EventSource and integrity advisories. The override names
`miniflare@5.20260926.1-alpha` explicitly because an unversioned npm override
does not match that prerelease. Remove it when Wrangler brings a Miniflare
version with a patched Undici dependency; keep the dependency audit clean.

## Deployment and rollback

Pull requests into `beta` validate both packages without publishing a Worker.
Coolify site deployment and exact-image-digest promotion are independent of
the production-provider Worker release. A production Worker deployment must
apply migrations, deploy `portfolio-chat`, and verify both the site and Worker
health endpoints. Worker secrets remain stored by Cloudflare across code
deployments.

To disable the chatbot in an environment, roll its static site back to a
release from before the widget and restore the preceding Worker deployment or
remove its route. Neither action requires an Nginx, Tunnel, or portfolio-LXC
change. Rolling back Worker code does not delete D1 data or reverse migrations.
