import { test, expect } from '@playwright/test';

test('mobile native TOC leaves its destination below the wrapped sticky header', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/projects/multi-node-portfolio/');
  await page.evaluate(() => document.fonts.ready);
  const toc = page.locator('[data-toc-details]');
  await toc.locator('summary').focus();
  await page.keyboard.press('Enter');
  await expect(toc).toHaveAttribute('open', '');
  await page.keyboard.press('Tab');
  await expect(toc.getByRole('link', { name: 'Overview', exact: true })).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(toc).not.toHaveAttribute('open', '');
  await expect(page).toHaveURL(/#overview$/);
  await expect.poll(() => page.evaluate(() => {
    const heading = document.getElementById('overview')!.getBoundingClientRect();
    const header = document.querySelector('[data-site-header] .header-inner')!.getBoundingClientRect();
    return heading.top - header.bottom;
  })).toBeGreaterThanOrEqual(12);
});

for (const viewport of [{ width: 1440, height: 700 }, { width: 1024, height: 600 }]) {
  test(`case-study TOC follows scroll jumps at ${viewport.width}x${viewport.height}`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.goto('/projects/kanterlabs-homelab');
    await page.evaluate(() => document.fonts.ready);

    const links = page.locator('.toc-sidebar a');
    // Jump in both directions, without clicking a TOC link or crossing every
    // intervening heading. The marker must identify the section being read.
    for (const index of [3, 1, 4, 2]) {
      const id = await links.nth(index).getAttribute('data-heading');
      await page.evaluate((headingId) => {
        const heading = document.getElementById(headingId!)!;
        window.scrollTo(0, heading.getBoundingClientRect().top + window.scrollY - 150);
      }, id);
      await expect(page.locator('.toc-link-active')).toHaveAttribute('data-heading', id!);
      await expect(page.locator('.toc-link-active')).toHaveAttribute('aria-current', 'location');
    }
  });
}
