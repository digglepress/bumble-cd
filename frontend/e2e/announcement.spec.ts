import { expect, test, type Locator } from '@playwright/test';
import { signIn } from './session';

// Leave room for headings that wrap under the Linux runner's system fonts.
const frame = { width: 960, height: 540 };
const fullViews = [
  'autoscaling', 'admission', 'recovery',
  'networks', 'attachment', 'upgrades', 'dependencies', 'init', 'companion', 'stateful', 'volumes', 'clusters',
  'policies', 'routing', 'gateway',
];
const desktop = process.env.ANNOUNCEMENT_SCREENS?.split(',').every(name => fullViews.includes(name));
const scale = desktop ? 3 : 4;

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
  async function networks() {
    await page.goto('/networks/');
    await page.getByRole('button', { name: /Inventory.*Staging/ }).click();
    const attach = page.getByRole('button', { name: 'Attach network', exact: true });
    await expect(attach).toBeVisible();
    return attach;
  }

  async function workload(phase?: 'init' | 'companion'): Promise<[Locator]> {
    await page.goto('/apps/1/workload/');
    await page.getByLabel('Add dependency').selectOption({ label: 'demo-database' });
    const dependency = page.getByLabel('Condition for demo-database');
    await expect(dependency).toHaveValue('healthy');
    if (!phase) return [dependency];
    await page.getByLabel('Step type').selectOption(phase);
    await page.getByRole('button', { name: 'Add step' }).click();
    const init = phase === 'init';
    await page.getByRole('textbox', { name: /^Name/ }).fill(init ? 'check-postgres' : 'cache');
    await page.getByLabel('Container image').fill(init ? 'postgres:17' : 'redis:8-alpine');
    await page.getByRole('textbox', { name: /^Command/ }).fill(
      init ? 'pg_isready -h demo-database -p 5432' : 'redis-server --maxmemory 64mb --maxmemory-policy allkeys-lru'
    );
    const editor = page.getByRole('region', { name: 'Containers and hooks' });
    await editor.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 106));
    return [editor];
  }

  // Synthetic observations only. Never contact a storage backend or a database client.
  async function operations(tab: 'stateful' | 'volumes' | 'clusters'): Promise<[Locator]> {
    await page.route('**/api/ui/v1/operations/', async route => {
      const data = await (await route.fetch()).json();
      const members = [0, 1, 2].map(i => ({
        id: i + 1, ordinal: i, name: 'orders-' + i, volume: 'set-1-orders-' + i,
        state: 'healthy', node: 'worker-10' + (i + 1), storage: 'available',
      }));
      data.environments = [{ id: 1, name: 'Storefront / Production' }];
      data.services = [{ id: 1, name: 'Storefront / Production / orders-0' }];
      data.stateful = [{ id: 1, name: 'orders', scope: 1, revision: 1, desired: 3, state: 'ready',
        message: 'Ordered rollout complete.', image: 'postgres:17', members }];
      data.destinations = [{ id: 1, name: 'Production backups' }];
      data.volumes = [{ id: 1, name: members[0].volume, node: members[0].node, service: 1,
        state: 'available', driver: 'team-ceph', size_gib: 32, target: '/var/lib/postgresql/data',
        capacity: 32 * 2 ** 30, usage: 7 * 2 ** 30, monitor: true, managed: true,
        provisioning: false, generation: 1, archives: [] }];
      data.clusters = [{ name: 'orders', engine: 'PostgreSQL · Patroni', state: 'healthy',
        revision: 1, checked: new Date().toISOString(), fresh: true, message: 'Topology refreshed.',
        members: members.map(({ name }, i) => ({ name, role: i ? 'Replica' : 'Leader', healthy: true,
          status: i ? 'streaming' : 'running', lag: ['', '0 MB', '1 MB'][i], action: i === 1 ? 'promote' : '' })) }];
      await route.fulfill({ json: data });
    }, { times: 1 });
    await page.goto('/operations/?tab=' + tab);
    if (tab === 'volumes') {
      await page.getByLabel('Snapshot destination').selectOption('1');
      const volume = page.getByRole('region', { name: 'set-1-orders-0' });
      await volume.getByLabel('Original volume name').fill('orders-0-before-expansion');
      await volume.getByLabel('New capacity').fill('64');
      await volume.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 68));
      return [volume];
    }
    await expect(page.getByRole('button', { name: tab === 'stateful' ? 'Apply replica count' : 'Promote replica' })).toBeVisible();
    if (tab === 'stateful') {
      await page.getByRole('button', { name: 'Stateful', exact: true })
        .evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 74));
    }
    return [page.getByRole('region', { name: 'orders', exact: true })];
  }

  async function networking(view: 'policies' | 'routing' | 'gateway'): Promise<[Locator]> {
    const button = (name: string) => page.getByRole('button', { name, exact: true });
    let panel: Locator;
    if (view === 'policies') {
      await page.route('**/api/ui/v1/networks/policies/', route => route.fulfill({ json: {
        revision: 3, nodes: ['manager-01', 'worker-01', 'worker-02'].map(name => ({ name, state: 'applied' })),
        selectors: { 's:1': 'Storefront / Production / api', 's:2': 'Storefront / Production / postgres' },
        groups: [{ name: 'PostgreSQL clients', direction: 'in', targets: ['s:2'],
          rules: [{ peer: 's:1', action: 'allow', port: 5432 }] }],
      } }), { times: 1 });
      await page.goto('/networks/');
      panel = button('Network policies');
      await panel.click();
      await expect(page.getByLabel('Group name')).toHaveValue('PostgreSQL clients');
    } else {
      await page.route('**/api/ui/v1/services/1/traffic/', route => route.fulfill({ json: {
        revision: 4, status: 'Configured', sections: ['private', 'gateway'], enabled: ['private', 'gateway'],
        peers: [{ id: 3, name: 'canary-api' }],
        private: { alias: 'api.internal', sticky: true, tls: true, alternate: 3, weight: 15 },
        gateway: { allow: ['10.0.0.0/8'], deny: ['10.0.1.0/24'], origins: ['https://app.example.org'],
          rate: 100, limit: 2048, breaker: true, request: { 'X-Region': 'eu-west' }, response: { 'Cache-Control': 'no-store' } },
      } }), { times: 1 });
      await page.goto('/apps/1/networks/');
      panel = button('Private routing and API gateway');
      await panel.click();
      await expect(page.getByLabel('Private DNS alias')).toHaveValue('api.internal');
      if (view === 'gateway') {
        panel = button('API gateway');
        await panel.click();
        await expect(page.getByLabel('Requests per second')).toHaveValue('100');
      }
    }
    await panel.blur();
    // Service pages have a second sticky bar for the service tabs.
    await panel.evaluate((el, offset) => window.scrollBy(0, el.getBoundingClientRect().top - offset),
      { policies: 74, routing: 104, gateway: 128 }[view]);
    return [panel];
  }

  async function platform(view: 'autoscaling' | 'admission' | 'recovery'): Promise<[Locator]> {
    if (view === 'autoscaling') {
      await page.goto('/apps/3/scaling/');
      await page.getByLabel('Mode').selectOption('automatic');
      await page.getByLabel('Event metric').selectOption('redis');
      await page.getByLabel('Daily window').fill('08:00-18:00');
      await page.getByLabel('Daily window').blur();
    } else {
      await page.route('**/api/ui/v1/operations/inspect/', async route => {
        const data = await (await route.fetch()).json();
        data.policies.forEach((p: { admission: object }) => {
          p.admission = { memory: true, health: true, backup: true, registries: ['docker.io', 'ghcr.io'] };
        });
        data.budgets.forEach((b: { minimum_available: number }) => { b.minimum_available = 2; });
        const at = '2026-10-05T03:00:00Z';
        data.recovery = {
          schedule: { last_success_at: at, next_run: '2026-10-06T03:00:00Z' },
          archives: ['database', 'volume'].map((kind, i) => ({
            id: 12 - i, name: ['orders', 'storefront-assets'][i], kind, created: at, checked: '2026-10-05T03:15:00Z',
            status: 'verified', message: 'Size and SHA-256 match.', remote: true, size: (i + 2) * 1024000,
          })),
        };
        await route.fulfill({ json: data });
      }, { times: 1 });
      await page.goto('/operations/?tab=' + (view === 'admission' ? 'policies' : 'recovery'));
    }
    const name = { autoscaling: 'Resource targets', admission: 'Deployment requirements', recovery: 'Recovery archives' }[view];
    const panel = page.getByRole('region', { name, exact: true });
    await panel.evaluate(el => window.scrollBy(0, el.getBoundingClientRect().top - 110));
    return [panel];
  }

  const views = {
    autoscaling: () => platform('autoscaling'),
    admission: () => platform('admission'),
    recovery: () => platform('recovery'),
    policies: () => networking('policies'),
    routing: () => networking('routing'),
    gateway: () => networking('gateway'),
    stateful: () => operations('stateful'),
    volumes: () => operations('volumes'),
    clusters: () => operations('clusters'),
    dependencies: () => workload(),
    init: () => workload('init'),
    companion: () => workload('companion'),
    networks: async () => [await networks()],
    attachment: async () => {
      await (await networks()).click();
      const dialog = page.getByRole('dialog');
      await dialog.getByLabel('Attach to').selectOption('service');
      await dialog.getByPlaceholder('Choose a target').click();
      await page.getByRole('option', { name: /storefront-api/ }).click();
      await expect(dialog.getByText(/Connectivity changes/)).toBeVisible();
      return [dialog];
    },
    upgrades: async () => {
      await page.goto('/upgrade/');
      const updates = page.getByRole('region', { name: 'Control plane updates' });
      await expect(updates.getByText(/paused.*healthy services/i)).toBeVisible();
      await expect(updates.getByRole('button', { name: 'Upgrade', exact: true })).toBeDisabled();
      return [updates];
    },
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
      return [header, page.locator('.wg-table-wrap').filter({ has: page.getByRole('table') })];
    },
    catalog: async () => {
      await page.goto('/apps/environments/1/new/');
      await expect(page.getByText('PostgreSQL', { exact: true }).first()).toBeVisible();
      await page.getByLabel('Category', { exact: true }).selectOption({ label: 'Object Storage' });
      await page.getByRole('button', { name: 'Grid view' }).click();
      return [header, page.getByRole('region', { name: 'Object Storage' })];
    },
  } satisfies Record<string, () => Promise<[Locator, Locator?]>>;

  async function capture(path: string, full: boolean, [first, last = first]: [Locator, Locator?]) {
    const html = page.locator('html');
    await expect(html).toHaveAttribute('data-theme', 'light');
    await expect(html).toHaveAttribute('data-mantine-color-scheme', 'light');
    await expect(html).toHaveCSS('color-scheme', 'light');
    await expect(first).toBeVisible();
    await expect(last).toBeVisible();
    await page.mouse.move(0, 0);
    if (full) {
      await page.evaluate(async () => { await document.fonts.ready; });
      await page.screenshot({ path, animations: 'disabled', caret: 'hide', scale: 'device' });
      return;
    }
    // Keep adjacent navigation and sections out of the centered crop.
    await first.evaluate(element => { element.style.marginTop = '128px'; });
    await last.evaluate(element => { element.style.marginBottom = '128px'; });
    await page.evaluate(async () => {
      window.scrollTo(0, 0);
      await document.fonts.ready;
      await new Promise<void>(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve())));
    });

    const start = await first.boundingBox();
    const end = await last.boundingBox();
    if (!start || !end) throw new Error('Release panel disappeared before capture');
    const height = end.y + end.height - start.y;
    expect(height, 'Keep the complete panel inside the 16:9 frame').toBeLessThanOrEqual(frame.height);
    const y = Math.round(start.y - (frame.height - height) / 2);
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
    const full = fullViews.includes(view);
    await page.setViewportSize(desktop
      ? { width: 1280, height: 720 }
      : { width: frame.width, height: full ? frame.height : frame.height * 3 });
    const panels = await views[view as keyof typeof views]();
    await capture(directory + '/' + (index + 1) + '.png', full, panels);
  }
});
