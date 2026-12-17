import { expect, test } from '@playwright/test';
import { signIn } from './session';

test('catalog filtering and configuration stay in the selected environment', async ({ page }) => {
  await signIn(page);
  await page.goto('/apps/environments/1/new/');
  await expect(page.getByRole('link', { name: /^Configure / })).toHaveCount(18);
  await page.getByRole('button', { name: 'Grid view' }).click();
  await page.getByLabel('Category', { exact: true }).selectOption('Object Storage');
  await expect(page.getByRole('link', { name: /^Configure / })).toHaveCount(2);
  await page.getByLabel('Search templates').fill('Garage');
  await expect(page.getByRole('link', { name: 'Configure SILO' })).toHaveCount(0);
  await page.getByRole('link', { name: 'Configure Garage' }).click();
  await expect(page).toHaveURL(/environments\/1\/new\/templates\/garage\//);
  await expect(page.getByLabel('Service name', { exact: false })).toHaveValue('garage');
  await page.getByRole('button', { name: 'Persistent storage' }).click();
  await expect(page.getByLabel('Data directory')).toHaveValue('/var/lib/garage');
  await page.goto('/apps/environments/1/new/templates/wordpress/');
  await page.getByRole('button', { name: 'Database connection' }).click();
  await expect(page.getByRole('link', { name: 'Configure a database' })).toHaveAttribute('href', '/apps/environments/1/new/templates/mysql/');
});

test('SQL manager requires confirmation and reports unavailable replicas', async ({ page }) => {
  await signIn(page);
  await page.goto('/apps/2/');
  await page.getByRole('link', { name: 'Manage', exact: true }).click();
  await page.getByRole('button', { name: 'Check health and statistics' }).click();
  await expect(page.getByText(/running replica|Cannot reach this Swarm service/)).toBeVisible();
  await page.getByRole('button', { name: 'Databases', exact: true }).click();
  await page.getByRole('button', { name: 'Drop database' }).click();
  const submit = page.getByRole('button', { name: 'Drop database' }).last();
  await expect(submit).toBeDisabled();
  await page.getByLabel('Type demo-database to confirm').fill('demo-database');
  await expect(submit).toBeEnabled();
  await page.getByRole('button', { name: 'Member access' }).click();
  await expect(page.getByRole('button', { name: 'Save assignments' })).toBeVisible();
});
