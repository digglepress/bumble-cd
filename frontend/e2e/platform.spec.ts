import { test, expect } from '@playwright/test';
import { signIn } from './session';

test('review deployment policies, budgets, archives, incidents and logs', async ({ page }) => {
  test.setTimeout(120000);
  await signIn(page);
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  async function capture(name: string) {
    const dir = process.env.BUMBLECD_SCREENSHOTS;
    if (!dir) return;
    for (const theme of ['light', 'dark']) {
      if (theme === 'dark') await button('Switch to dark theme').click();
      for (const width of [390, 1440]) {
        await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
        await page.evaluate(() => window.scrollTo(0, 0));
        await page.screenshot({ path: dir + '/' + name + '-' + theme + '-' + width + '.png', fullPage: true, animations: 'disabled' });
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
      }
    }
    await button('Switch to light theme').click();
  }
  await page.goto('/operations/?tab=policies');
  await expect(button('Save budget')).toBeVisible();
  await capture('policies');
  await button('Save requirements').click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click();
  await button('Recovery').click();
  await expect(button('Check impact')).toBeVisible();
  await button('Check impact').click();
  await expect(page.getByText(/Named volumes ·/)).toBeVisible();
  await capture('recovery');
  await button('Incidents').click();
  await expect(page.getByRole('heading', { name: 'Service incidents' })).toBeVisible();
  await capture('incidents');
  await button('Cluster logs').click();
  await page.getByLabel('Contains').fill('timeout');
  await button('Search logs').click();
  await expect(page.getByText(/\/ demo-service$/).first()).toBeVisible();
  await capture('logs');
  await page.getByLabel('Search name').fill('Gateway timeouts');
  await button('Save search').click();
  await page.getByLabel('Saved search').selectOption({ label: 'Gateway timeouts' });
  await expect(page.getByLabel('Contains')).toHaveValue('timeout');
  await button('Remove search').click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(page.getByText('Search removed.')).toBeVisible();
  await button('Topology').click();
  await button('Show dependencies').click();
  await expect(page.getByText(/Last sample|No services in this environment/).first()).toBeVisible();
  await capture('topology');
  await button('Stack plans').click();
  await expect(button('Generate plan')).toBeVisible();
  await capture('targets');
  await page.route('**/api/ui/v1/operations/', async route => {
    const data = await (await route.fetch()).json();
    await route.fulfill({ json: { ...data, remote_swarms: ['west'] } });
  }, { times: 1 });
  await page.route('**/api/ui/v1/cluster/peers/', async route => {
    if (route.request().method() === 'GET') return route.continue();
    await route.fulfill({ json: { services: [
      { id: 4, slug: 'orders', project: 'shop', environment: 'production', image: 'nginx:alpine', replicas: 3,
        latest: 6, state: 'submitted', review: 'synthetic' },
    ] } });
  });
  await page.goto('/operations/?tab=remote');
  await button('Inspect cluster').click();
  await expect(page.getByText('shop / production / orders')).toBeVisible();
  await capture('remote');
  await button('Deploy').click();
  await expect(page.getByRole('dialog')).toContainText('on west');
  await page.getByRole('dialog').getByRole('button', { name: 'Cancel' }).click();
  if (process.env.BUMBLECD_SCREENSHOTS) {
    await page.goto('/apps/3/scaling/');
    await page.getByLabel('Mode').selectOption('automatic');
    await page.getByLabel('Event metric').selectOption('redis');
    await page.getByLabel('Daily window').fill('08:00-18:00');
    await capture('scaling');
  }
});
