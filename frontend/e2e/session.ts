import { expect, type Page } from '@playwright/test';

export async function signIn(page: Page, username = 'browser-operator', password = 'local-browser-test-password') {
  await page.goto('/login/');
  await page.locator('[name=username]').fill(username);
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.locator('[name=password]').fill(password);
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
}
