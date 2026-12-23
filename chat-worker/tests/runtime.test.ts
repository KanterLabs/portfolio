import { expect, it } from 'vitest';
import { unstable_dev } from 'wrangler';

// A dry run bundles the module without checking that workerd can load its exports.
it('boots the production Worker locally with admission and history bindings', async () => {
  const worker = await unstable_dev('src/index.ts', {
    env: 'production',
    local: true,
    persist: false,
    ip: '127.0.0.1',
    port: 0,
    inspectorPort: 0,
    experimental: { disableExperimentalWarning: true, disableDevRegistry: true, watch: false },
  });
  try {
    const health = await worker.fetch('/api/chat/health');
    expect(health.status).toBe(200);
    expect(await health.json()).toMatchObject({
      service: 'portfolio-chat',
      environment: 'production',
      historyConfigured: true,
      rateLimitConfigured: true,
      retentionDays: 30,
    });
  } finally {
    await worker.stop();
  }
}, 30_000);
