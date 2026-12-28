import { test, expect } from '@playwright/test';
import { signIn } from './session';

test('inspect topology and policies, save a private endpoint and protect domains', async ({ page }) => {
  test.setTimeout(100000);
  await signIn(page);
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  async function capture(name: string) {
    const dir = process.env.BUMBLECD_SCREENSHOTS;
    if (!dir) return;
    for (const theme of ['light', 'dark']) {
      if (theme === 'dark') await button('Switch to dark theme').click();
      for (const [width, height] of [[390, 844], [1440, 900]]) {
        await page.setViewportSize({ width, height });
        await page.evaluate(() => {
          if (document.activeElement instanceof HTMLElement) document.activeElement.blur();
          window.scrollTo({ top: 0, behavior: 'instant' });
        });
        if (name === 'policies') {
          const pill = await page.locator('.mantine-Pill-root').first().boundingBox();
          expect(pill?.height).toBeLessThan(90);
        }
        await page.screenshot({ path: dir + '/' + name + '-' + theme + '-' + width + '.png', animations: 'disabled', fullPage: true });
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      }
    }
    await button('Switch to light theme').click();
  }
  await page.goto('/networks/');
  await button('Network topology').click();
  await expect(page.getByText(/Configured network membership/)).toBeVisible();
  await capture('topology');
  await button('Network policies').click();
  await button('Add rule group').click();
  await page.getByLabel('Group name').fill('Test access');
  await page.getByRole('combobox', { name: 'Apply to' }).click();
  await page.getByRole('option', { name: /demo-service/ }).click();
  await page.keyboard.press('Escape');
  await page.getByRole('combobox', { name: 'Source' }).click();
  await page.getByRole('option', { name: 'All private services' }).click();
  await page.getByLabel('TCP and UDP port').fill('22');
  await capture('policies');
  await button('Save policies').click();
  await expect(page.getByText(/Agent coverage .*Revision 1/)).toBeVisible();
  await button('Remove group').click();
  await button('Save policies').click();
  await expect(page.getByText(/Agent coverage .*Revision 2/)).toBeVisible();
  // Other specs queue work for demo-service. Traffic edits require an idle service.
  await page.goto('/apps/environments/1/new/registry/');
  const slug = 'traffic-' + Date.now();
  await page.getByLabel('Service name').fill(slug);
  await page.getByLabel('Source connection').selectOption({ label: 'Docker Hub (docker.io)' });
  await page.getByLabel('Image reference').fill('nginx:alpine');
  await button('Save service').click();
  await page.locator('a[href^="/apps/"][href$="/networks/"]').click();
  await button('Private routing and API gateway').click();
  await page.getByLabel('Private DNS alias').fill(slug + '.internal');
  await page.getByLabel('Internal TLS').check();
  await button('Save load balancer').click();
  await expect(page.getByLabel(/Public certificate/)).toHaveValue(/BEGIN CERTIFICATE/);
  await capture('private');
  await button('API gateway').click();
  await page.getByLabel('Requests per second').fill('15');
  await page.getByLabel('Denied IPs and CIDRs').fill('192.0.2.4');
  await capture('gateway');
  await button('Save gateway').click();
  await expect(page.getByText(/Revision 2$/)).toBeVisible();
  await button('API gateway').click();
  await expect(page.getByLabel('Requests per second')).toHaveValue('15');
  await button('Disable gateway').click();
  await button('Confirm removal').click();
  await expect(page.getByText(/Revision 3$/)).toBeVisible();
  await button('Disable load balancer').click();
  await button('Confirm removal').click();
  await expect(page.getByText(/Revision 4$/)).toBeVisible();
});
