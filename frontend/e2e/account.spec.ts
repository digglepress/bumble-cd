import { expect, test } from '@playwright/test';

import { signIn } from './session';

test('changing a password clears sensitive fields and retains the session', async ({ page, context }) => {
  const updated = 'browser-fixture-changed-password';
  await signIn(page, 'browser-member');
  await page.getByRole('link', { name: 'Account', exact: true }).click();
  await page.locator('[name=old_password]').fill('local-browser-test-password');
  await page.locator('[name=new_password1]').fill(updated);
  await page.locator('[name=new_password2]').fill(updated);
  await page.getByRole('button', { name: 'Update password' }).click();
  await expect(page.getByText('Password updated successfully.')).toBeVisible();
  for (const name of ['old_password', 'new_password1', 'new_password2']) {
    await expect(page.locator('[name=' + name + ']')).toHaveValue('');
  }
  await page.getByRole('link', { name: 'Back to dashboard' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
  await context.clearCookies();
  await signIn(page, 'browser-member', updated);
});

test('a member override survives reload without changing the shared role', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: 'Team', exact: true }).click();
  const refresh = () => page.waitForResponse(response =>
    response.url().endsWith('/api/ui/v1/panels/team/') && response.request().method() === 'GET' && response.ok());
  await page.getByLabel('Role name').fill('Release reviewers');
  await Promise.all([refresh(), page.getByRole('button', { name: 'Create role', exact: true }).click()]);
  const permission = page.getByRole('checkbox', { name: 'Use service terminal', exact: true });
  await permission.check();
  await Promise.all([refresh(), page.getByRole('button', { name: 'Save role permissions' }).click()]);
  await expect(permission).toBeChecked();
  const card = (username: string) => page.locator('.mantine-Card-root').filter({
    has: page.getByText(username, { exact: true }),
  });
  for (const username of ['browser-member', 'browser-peer']) {
    const member = card(username);
    await member.getByRole('combobox', { name: 'Role', exact: true }).selectOption({ label: 'Release reviewers' });
    if (username === 'browser-member') {
      await member.getByRole('combobox', { name: 'Use service terminal' }).selectOption('deny');
    }
    await Promise.all([refresh(), member.getByRole('button', { name: 'Save member access' }).click()]);
  }
  await page.reload();
  await expect(permission).toBeChecked();
  await expect(card('browser-member').getByRole('combobox', { name: 'Use service terminal' })).toHaveValue('deny');
  await expect(card('browser-peer').getByRole('combobox', { name: 'Use service terminal' })).toHaveValue('inherit');
});

test('OAuth setup reaches the provider handoff after client-side navigation', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: 'Integrations', exact: true }).click();
  await page.locator('a[href^="/apps/git-integrations/bitbucket/setup/"]').click();
  await page.locator('[name=client_id]').fill('browser-client-id');
  await page.locator('[name=client_secret]').fill('browser-client-secret');
  // Intercept the external handoff before any request can reach the provider.
  await page.route('https://bitbucket.org/**', route => route.fulfill({ contentType: 'text/html', body: 'Provider consent fixture' }));
  await page.getByRole('button', { name: 'Save and connect' }).click();
  await expect(page.getByText('Provider consent fixture')).toBeVisible();
  const url = new URL(page.url());
  expect(url.pathname).toBe('/site/oauth2/authorize');
  expect(url.searchParams.get('client_id')).toBe('browser-client-id');
  expect(url.searchParams.get('state')).toBeTruthy();
  expect(url.href).not.toContain('browser-client-secret');
});
