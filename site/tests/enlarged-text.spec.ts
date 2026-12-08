import { expect, test } from '@playwright/test';

test('homelab remains within the viewport with 200% text', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto('/projects/kanterlabs-homelab/');
  await page.evaluate(() => { document.documentElement.style.fontSize = '32px'; });
  await page.evaluate(() => document.fonts.ready);
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(375);

  const inlineCode = page.locator('p code').filter({ hasText: 'KanterLabs/infrastructure' });
  await expect(inlineCode).toHaveCount(1);
  expect(await inlineCode.evaluate((el) => el.getBoundingClientRect().right)).toBeLessThanOrEqual(375);

  const nodesFit = await page.locator('.dd-node').evaluateAll((nodes) => nodes.every((node) =>
    [...node.children].every((child) => child.getBoundingClientRect().right <= node.getBoundingClientRect().right),
  ));
  expect(nodesFit).toBe(true);
});
