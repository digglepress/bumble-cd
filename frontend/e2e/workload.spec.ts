import { expect, test } from '@playwright/test';
import { signIn } from './session';

test('define and persist service dependencies, hooks and companion containers', async ({ page }) => {
  await signIn(page);
  await page.goto('/apps/1/');
  await page.getByRole('link', { name: 'Workload', exact: true }).click();
  await page.getByLabel('Add dependency').selectOption({ label: 'demo-database' });
  await page.getByRole('button', { name: 'Add step' }).click();
  await page.getByRole('textbox', { name: /^Name/ }).fill('cache');
  await page.getByLabel('Container image').fill('redis:8');
  await page.getByLabel('Step type').selectOption('pre_deploy');
  await page.getByRole('button', { name: 'Add step' }).click();
  await page.getByRole('textbox', { name: /^Name/ }).first().fill('migrate');
  await page.getByRole('textbox', { name: /^Command/ }).first().fill('echo ready');
  await page.getByRole('button', { name: 'Save workload' }).click();
  await expect(page.getByText(/Saved changes are waiting/)).toBeVisible();
  await page.reload();
  await expect(page.getByLabel('Condition for demo-database')).toHaveValue('healthy');
  await expect(page.getByRole('textbox', { name: /^Name/ }).last()).toHaveValue('cache');
  await expect(page.getByRole('textbox', { name: /^Command/ }).first()).toHaveValue('echo ready');
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.getByRole('button', { name: 'Save workload' })).toBeVisible();
  await page.getByRole('button', { name: 'Remove step' }).first().click();
  await page.getByRole('button', { name: 'Remove step' }).click();
  await page.getByRole('button', { name: 'Remove', exact: true }).click();
  await page.getByRole('button', { name: 'Save workload' }).click();
  await expect(page.getByText(/Saved changes are waiting/)).toHaveCount(0);
});
