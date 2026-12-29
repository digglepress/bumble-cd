import { expect, test } from '@playwright/test';
import { signIn } from './session';

test.use({ baseURL: 'https://localhost:8770', ignoreHTTPSErrors: true });

test('register, sign in and revoke a discoverable passkey', async ({ page, context }) => {
  test.setTimeout(90000);
  const devtools = await context.newCDPSession(page);
  await devtools.send('WebAuthn.enable');
  await devtools.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true,
    isUserVerified: true, automaticPresenceSimulation: true,
  } });
  await signIn(page, 'browser-peer');
  async function manage(action: string) {
    await page.getByRole('link', { name: 'Account', exact: true }).first().click();
    await page.getByRole('button', { name: 'Manage sign-in methods' }).click();
    await page.getByLabel('Confirm your password', { exact: true }).fill('local-browser-test-password');
    await page.getByRole('button', { name: action }).click();
  }
  await manage('Add passkey');
  await expect(page.getByRole('button', { name: 'Remove passkey' })).toBeVisible();
  await context.clearCookies();
  await page.goto('/login/');
  await page.getByRole('button', { name: 'Use a passkey' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
  await manage('Remove passkey');
  await expect(page.getByRole('button', { name: 'Add passkey' })).toBeVisible();
});
