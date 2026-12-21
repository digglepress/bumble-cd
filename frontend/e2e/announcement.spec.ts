import { expect, test } from '@playwright/test';
import { signIn } from './session';

// Run alone against the in-memory Swarm and temporary database in server.py.
test('capture release screenshots', async ({ page }) => {
  const directory = process.env.ANNOUNCEMENT_DIR;
  test.skip(!directory, 'Only the release media job needs full-resolution captures');
  test.setTimeout(90000);
  await signIn(page);
  const views = {
    dashboard: async () => {
      await page.goto('/');
      await expect(page.getByText('Recent projects', { exact: true })).toBeVisible();
    },
    monitoring: async () => {
      await page.goto('/apps/3/monitoring/');
      await expect(page.getByRole('img', { name: /Response time/ })).toBeVisible();
      await expect(page.getByText('Replica 1 · sampletask')).toBeVisible();
    },
    jobs: async () => {
      await page.goto('/apps/3/');
      await page.getByRole('link', { name: 'Jobs', exact: true }).click();
      await page.getByRole('button', { name: 'New job' }).click();
      await page.getByLabel('Job name').fill('daily-report');
      await page.getByLabel('Schedule (UTC)').fill('0 9 * * 1-5');
      await page.getByLabel('Command', { exact: false }).filter({ visible: true }).last().fill('echo report-ready');
      await page.getByRole('button', { name: 'Save job' }).click();
      await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'View output' }).first()).toBeVisible();
    },
    servers: async () => {
      await page.goto('/servers/');
      await expect(page.getByText('worker-101', { exact: true }).first()).toBeVisible();
    },
    catalog: async () => {
      await page.goto('/apps/environments/1/new/');
      await expect(page.getByText('PostgreSQL', { exact: true }).first()).toBeVisible();
    },
  };
  const screens = process.env.ANNOUNCEMENT_SCREENS!.split(',');
  expect(new Set(screens).size).toBe(3);
  expect(screens).toHaveLength(3);
  for (const [index, view] of screens.entries()) {
    expect(Object.hasOwn(views, view)).toBe(true);
    await views[view as keyof typeof views]();
    await page.evaluate(() => document.fonts.ready);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({
      path: directory + '/' + (index + 1) + '.png', fullPage: true,
      animations: 'disabled', caret: 'hide', scale: 'device',
    });
  }
});

test.use({
  viewport: { width: 1440, height: 900 }, deviceScaleFactor: 2, colorScheme: 'light',
});
