import { test, expect } from '@playwright/test';
import { signIn } from './session';

test('create a network, inherit it, retain a direct link, then remove it', async ({ page }) => {
  test.setTimeout(70000);
  await signIn(page);
  // Other tests queue deployments in the shared Staging fixture.
  const csrf = await page.evaluate(() => JSON.parse(document.getElementById('bumblecd-bootstrap')!.textContent!).csrf);
  const headers = { 'X-CSRFToken': csrf };
  const created = await page.request.post('/api/ui/v1/projects/1/', { headers, data: { name: 'Network QA' } });
  expect(created.ok()).toBe(true);
  const environment = (await created.json()).url;
  const service = await page.request.post('/api/ui/v1/panels/environments/' + environment.split('/')[3] + '/new/registry/', {
    headers, data: { slug: 'api', connection: '1', image: 'nginx:alpine', port: '80', replicas: '1' },
  });
  expect(service.ok()).toBe(true);
  const serviceUrl = '/apps/' + (await service.json()).url.split('/')[2] + '/networks/';
  async function capture(stage: string) {
    const dir = process.env.BUMBLECD_SCREENSHOTS;
    if (!dir) return;
    for (const [width, height] of [[1440, 900], [390, 844]]) {
      await page.setViewportSize({ width, height });
      await page.screenshot({ path: dir + '/network-' + stage + '-' + width + '.png', animations: 'disabled', fullPage: true });
      expect(await page.evaluate(() => document.body.scrollWidth <= window.innerWidth)).toBe(true);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  }
  await page.getByRole('link', { name: 'Networks', exact: true }).first().click();
  const network = 'shared-test';
  const entry = page.getByRole('button', { name: new RegExp(network + '.*Custom') });
  const dialog = page.getByRole('dialog');
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  const confirm = async (name: string) => {
    await dialog.getByRole('button', { name }).click();
    await expect(dialog).toBeHidden();
  };
  await button('Create network').click();
  await dialog.getByLabel('Network name').fill(network);
  await capture('new');
  await confirm('Create network');
  await expect(entry).toBeVisible();
  const attach = async (url: string) => {
    await page.goto(url);
    await button('Attach network').click();
    await dialog.getByLabel('Network', { exact: true }).click();
    await page.getByRole('option', { name: /shared-test/ }).click();
    await capture('attach');
    await confirm('Attach network');
  };
  await capture('list');
  await button('Switch to dark theme').click();
  await capture('dark');
  await attach(environment);
  await attach(serviceUrl);
  await expect(page.getByText('Inherited + direct')).toBeVisible();
  await page.getByRole('button', { name: /shared-test/ }).click();
  await capture('direct');
  await page.goto(environment);
  await page.getByRole('button', { name: /shared-test/ }).click();
  await button('Detach network').click();
  await confirm('Detach network');
  await page.goto(serviceUrl);
  await expect(page.getByText('Direct', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: /shared-test/ }).click();
  await button('Detach network').click();
  await confirm('Detach network');
  await page.goto('/networks/');
  await entry.click();
  await button('Delete network').click();
  await dialog.getByLabel(/Type the network name/).fill(network);
  await confirm('Delete network');
  await expect(entry).toHaveCount(0);
});
