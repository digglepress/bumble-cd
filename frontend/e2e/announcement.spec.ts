import { expect, test, type Locator } from '@playwright/test';
import { signIn } from './session';

const frame = { width: 800, height: 450 };
const scale = 4;

test.use({
  // Leave space below the navigation to frame the selected panel without scrolling.
  viewport: { width: frame.width, height: frame.height * 3 },
  deviceScaleFactor: scale, colorScheme: 'light', reducedMotion: 'reduce',
});

// Run alone against the in-memory Swarm and temporary database in server.py.
test('capture release screenshots', async ({ page }) => {
  const directory = process.env.ANNOUNCEMENT_DIR;
  test.skip(!directory, 'Only the release media job needs full-resolution captures');
  test.setTimeout(90000);
  await page.addInitScript(() => localStorage.setItem('bumblecd_theme', 'light'));
  await signIn(page);

  const header = page.locator('.wg-page-header');
  const views = {
    dashboard: async () => {
      await page.goto('/');
      await expect(page.getByText('Recent projects', { exact: true })).toBeVisible();
      return [header, page.getByRole('region', { name: 'Cluster summary' })];
    },
    monitoring: async () => {
      await page.goto('/apps/3/monitoring/');
      await expect(page.getByRole('img', { name: /Response time/ })).toBeVisible();
      await expect(page.getByText('Replica 1 · sampletask')).toBeVisible();
      return [page.getByRole('region', { name: 'Resource usage' })];
    },
    jobs: async () => {
      await page.goto('/apps/3/jobs/');
      await page.getByRole('button', { name: 'New job' }).click();
      await page.getByLabel('Job name').fill('daily-report');
      await page.getByLabel('Schedule (UTC)').fill('0 9 * * 1-5');
      await page.getByLabel('Command', { exact: false }).filter({ visible: true }).last().fill('echo report-ready');
      await page.getByRole('button', { name: 'Save job' }).click();
      await expect(page.getByRole('button', { name: 'Pause' })).toBeVisible();
      await expect(page.getByRole('button', { name: 'View output' }).first()).toBeVisible();
      return [page.getByRole('alert').filter({ hasText: 'Job saved' }), page.getByRole('region', { name: 'Run history' })];
    },
    servers: async () => {
      await page.goto('/servers/');
      await expect(page.getByText('worker-101', { exact: true }).first()).toBeVisible();
      return [header, page.getByRole('table')];
    },
    catalog: async () => {
      await page.goto('/apps/environments/1/new/');
      await expect(page.getByText('PostgreSQL', { exact: true }).first()).toBeVisible();
      await page.getByLabel('Category', { exact: true }).selectOption({ label: 'Object Storage' });
      await page.getByRole('button', { name: 'Grid view' }).click();
      return [header, page.getByRole('region', { name: 'Object Storage' })];
    },
  } satisfies Record<string, () => Promise<[Locator, Locator?]>>;

  async function capture(path: string, [first, last = first]: [Locator, Locator?]) {
    const html = page.locator('html');
    await expect(html).toHaveAttribute('data-theme', 'light');
    await expect(html).toHaveAttribute('data-mantine-color-scheme', 'light');
    await expect(html).toHaveCSS('color-scheme', 'light');
    await expect(first).toBeVisible();
    await expect(last).toBeVisible();
    await page.mouse.move(0, 0);
    // Leave space for a centered crop without showing the preceding toolbar.
    await first.evaluate(element => { element.style.marginTop = '64px'; });
    await page.evaluate(async () => {
      window.scrollTo(0, 0);
      await document.fonts.ready;
      await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    });

    async function measure() {
      const start = await first.boundingBox();
      const end = await last.boundingBox();
      if (!start || !end) throw new Error('Release panel disappeared before capture');
      return { top: start.y, height: end.y + end.height - start.y };
    }

    // System fonts can wrap the heading and actions onto separate rows on Linux.
    // Fit before rasterizing, then measure again because responsive content can reflow.
    let panel = await measure();
    const available = frame.height - 20;
    if (panel.height > available) {
      await last.evaluate(element => { element.style.marginBottom = '64px'; });
      await page.evaluate(zoom => { document.body.style.zoom = String(zoom); }, available / panel.height);
      panel = await measure();
    }
    const { top, height } = panel;
    expect(height, 'Keep the complete panel inside the 16:9 frame').toBeLessThanOrEqual(frame.height);
    const y = Math.round(top - (frame.height - height) / 2);
    const png = await page.screenshot({
      path, clip: { x: 0, y, ...frame }, animations: 'disabled', caret: 'hide', scale: 'device',
    });
    // PNG IHDR records the actual dimensions even if the browser clipped the viewport.
    expect([png.readUInt32BE(16), png.readUInt32BE(20)]).toEqual([frame.width * scale, frame.height * scale]);
  }

  const screens = process.env.ANNOUNCEMENT_SCREENS!.split(',');
  expect(new Set(screens).size).toBe(3);
  expect(screens).toHaveLength(3);
  for (const [index, view] of screens.entries()) {
    expect(Object.hasOwn(views, view)).toBe(true);
    const panels = await views[view as keyof typeof views]();
    await capture(directory + '/' + (index + 1) + '.png', panels);
  }
});
