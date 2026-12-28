import { expect, test } from '@playwright/test';
import { signIn } from './session';

test('stateful configuration stays in its private environment and requires confirmation', async ({ page }) => {
  await signIn(page);
  await page.goto('/apps/environments/1/new/');
  await page.getByRole('link', { name: 'Create stateful set' }).click();
  await expect(page.getByRole('combobox', { name: /Environment/ })).toHaveValue('1');
  await page.getByLabel('Registry', { exact: false }).first().selectOption({ label: 'Docker Hub' });
  await page.getByPlaceholder('index').fill('cache');
  await page.getByPlaceholder('redis:8-alpine').fill('redis:8-alpine');
  await page.getByLabel('Driver / storage class').selectOption('local');
  await page.getByLabel('Container port').fill('6379');
  await page.getByRole('button', { name: 'Create and deploy' }).click();
  await expect(page.getByRole('button', { name: 'Confirm' })).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('button', { name: 'Confirm' })).toBeHidden();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByPlaceholder('index')).toHaveValue('cache');
  await page.getByRole('button', { name: 'Database HA' }).click();
  await expect(page.getByText(/Register a trusted administration client/)).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
