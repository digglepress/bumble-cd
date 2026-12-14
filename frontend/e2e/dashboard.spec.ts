import { expect, test, type Page } from '@playwright/test';

async function signIn(page: Page) {
  await page.goto('/login/');
  await page.locator('[name=username]').fill('browser-operator');
  await page.getByRole('button', { name: 'Continue' }).click();
  await page.locator('[name=password]').fill('local-browser-test-password');
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
}

async function openGitForm(page: Page) {
  await signIn(page);
  await page.goto('/apps/environments/1/new/git/');
  return {
    connection: page.getByRole('combobox', { name: 'Source connection' }),
    repos: page.getByRole('combobox', { name: 'Repository', exact: true }),
    branches: page.getByRole('combobox', { name: 'Git branch', exact: true }),
  };
}

const firstRepo = { name: 'example/private', url: 'https://github.com/example/private.git', default_branch: 'main' };
const secondRepo = { name: 'example/web', url: 'https://github.com/example/web.git', default_branch: 'stable' };

test('Git service sections keep source fields together and preserve collapsed settings', async ({ page }) => {
  const { connection, repos, branches } = await openGitForm(page);
  const toggle = (name: string) => page.getByRole('button', { name, exact: true });
  const service = toggle('Service configuration');
  const docker = toggle('Docker settings');
  await expect(service).toHaveAttribute('aria-expanded', 'true');
  for (const name of ['Docker settings', 'Health checks', 'Environment variables', 'Volumes']) {
    await expect(toggle(name)).toHaveAttribute('aria-expanded', 'false');
  }
  const [sourceBox, repoBox, branchBox] = await Promise.all([connection, repos, branches].map((item) => item.boundingBox()));
  expect(sourceBox!.y).toBe(repoBox!.y);
  expect(repoBox!.y).toBe(branchBox!.y);
  expect(sourceBox!.x).toBeLessThan(repoBox!.x);
  expect(repoBox!.x).toBeLessThan(branchBox!.x);
  const submodules = page.getByRole('group', { name: 'Submodule connections' });
  expect((await submodules.boundingBox())!.width).toBeGreaterThan(sourceBox!.width * 2);
  expect((await submodules.boundingBox())!.y).toBeGreaterThan((await page.getByLabel('Tags').boundingBox())!.y);
  await submodules.getByRole('checkbox').last().check();
  await docker.click();
  await expect(service).toHaveAttribute('aria-expanded', 'true');
  const settings = page.getByRole('region', { name: 'Docker settings' });
  await settings.getByLabel('Build directory').fill('services/web');
  const init = settings.getByLabel('Run an init process');
  await init.check();
  await expect(settings.locator('input, select').last()).toBeChecked();
  await docker.click();
  await service.click();
  await expect(connection).toBeHidden();
  await expect(init).toBeHidden();
  await service.click();
  await expect(submodules.getByRole('checkbox').last()).toBeChecked();
  await docker.click();
  await expect(settings.getByLabel('Build directory')).toHaveValue('services/web');
  await expect(init).toBeChecked();
});

test('service edit opens collapsed settings for browser and server validation errors', async ({ page }) => {
  await signIn(page);
  await page.goto('/apps/1/edit/');
  const docker = page.getByRole('button', { name: 'Docker settings' });
  const save = page.getByRole('button', { name: 'Save service' });
  const port = page.getByRole('spinbutton', { name: 'Port' });
  await expect(docker).toHaveAttribute('aria-expanded', 'false');
  await docker.click();
  await port.clear();
  await docker.click();
  await save.click();
  await expect(port).toBeFocused();
  await port.fill('8080');
  await page.getByLabel('Container working directory').fill('relative');
  await docker.click();
  await save.click();
  await expect(page.getByText('Enter an absolute directory inside the container.')).toBeVisible();
  await expect(docker).toHaveAttribute('aria-expanded', 'true');
});

test('Git connection loads repositories into the disabled inline select and resets dependent fields', async ({ page }) => {
  const { connection, repos, branches } = await openGitForm(page);
  const pending = Promise.withResolvers<void>();
  await page.route('**/git/repositories/?*', async (route) => {
    if (route.request().url().includes('/connections/2/')) {
      await pending.promise;
      await route.fulfill({ json: { items: [firstRepo], next: '' } });
    } else {
      await route.fulfill({ json: { items: [{ name: 'gitlab-repo', url: 'https://gitlab.com/demo/repo.git' }], next: '' } });
    }
  });
  await page.route('**/git/branches/?*', (route) => route.fulfill({ json: { items: ['main'], next: '' } }));
  await expect(repos).toBeDisabled();
  await expect(branches).toBeDisabled();
  await expect(page.getByRole('textbox', { name: 'Repository', exact: true })).toHaveCount(0);
  await expect(page.getByLabel('Choose repository')).toHaveCount(0);
  await connection.selectOption('2');
  await expect(repos).toBeDisabled();
  await expect(page.getByRole('status', { name: 'Loading repositories' })).toBeVisible();
  pending.resolve();
  await repos.selectOption({ label: firstRepo.name });
  await expect(branches).toHaveValue('main');
  await connection.selectOption('3');
  await expect(repos.getByRole('option', { name: 'gitlab-repo' })).toHaveCount(1);
  await expect(repos.getByRole('option', { name: firstRepo.name })).toHaveCount(0);
  await expect(repos).toHaveValue('');
  await expect(branches).toHaveValue('');
  await expect(branches).toBeDisabled();
});

test('Load more appends repositories in the select without changing the selected source', async ({ page }) => {
  const { connection, repos, branches } = await openGitForm(page);
  const cursors: string[] = [];
  await page.route('**/git/repositories/?*', async (route) => {
    const url = new URL(route.request().url());
    const cursor = url.searchParams.get('cursor') ?? '';
    cursors.push(cursor);
    await route.fulfill({ json: cursor === 'page-two'
      ? { items: [firstRepo, secondRepo], next: '' }
      : { items: [firstRepo], next: 'page-two' } });
  });
  await page.route('**/git/branches/?*', (route) => route.fulfill({ json: { items: ['main', 'dev'], next: '' } }));
  await connection.selectOption('2');
  await repos.selectOption(firstRepo.url);
  await branches.selectOption('dev');
  await expect(repos.getByRole('option').last()).toHaveText('Load more');
  await expect(page.getByRole('button', { name: /load more/i })).toHaveCount(0);
  expect(cursors).toEqual(['']);
  await repos.selectOption({ label: 'Load more' });
  await expect(repos.getByRole('option').last()).toHaveText(secondRepo.name);
  expect(cursors).toEqual(['', 'page-two']);
  await expect(repos.getByRole('option', { name: firstRepo.name })).toHaveCount(1);
  await expect(repos).toHaveValue(firstRepo.url);
  await expect(branches).toHaveValue('dev');
});

test('Load more can retry a failed page before a repository is selected', async ({ page }) => {
  const { connection, repos, branches } = await openGitForm(page);
  let attempt = 0;
  await page.route('**/git/repositories/?*', (route) => {
    const cursor = new URL(route.request().url()).searchParams.get('cursor');
    if (!cursor) return route.fulfill({ json: { items: [firstRepo], next: 'next-page' } });
    if (++attempt === 1) return route.fulfill({ status: 502 });
    return route.fulfill({ json: { items: [secondRepo], next: '' } });
  });
  await page.route('**/git/branches/?*', (route) => route.fulfill({ json: { items: ['stable'], next: '' } }));
  await connection.selectOption('2');
  await repos.selectOption({ label: 'Load more' });
  await expect(repos.getByRole('option').last()).toHaveText('Retry loading repositories');
  await expect(repos).toHaveValue('');
  await expect(branches).toBeDisabled();
  await repos.selectOption({ label: 'Retry loading repositories' });
  await expect(repos.getByRole('option').last()).toHaveText(secondRepo.name);
  await expect(repos).toHaveValue('');
  await repos.selectOption(secondRepo.url);
  await expect(branches).toHaveValue('stable');
});

test('Git branch follows the repository and submits the chosen branch with HEAD', async ({ page }) => {
  const { connection, repos, branches } = await openGitForm(page);
  const pending = Promise.withResolvers<void>();
  await page.route('**/git/repositories/?*', (route) => route.fulfill({ json: { items: [firstRepo, secondRepo], next: '' } }));
  await page.route('**/git/branches/?*', async (route) => {
    const params = new URL(route.request().url()).searchParams;
    if (params.get('repository') === firstRepo.url) {
      await route.fulfill({ json: { items: ['main'], next: '' } });
    } else if (params.get('cursor') === 'more-branches') {
      await pending.promise;
      await route.fulfill({ json: { items: ['feature/one'], next: '' } });
    } else {
      await route.fulfill({ json: { items: ['stable'], next: 'more-branches' } });
    }
  });
  await connection.selectOption('2');
  await repos.selectOption(firstRepo.url);
  await expect(branches).toHaveValue('main');
  await repos.selectOption(secondRepo.url);
  await expect(branches).toBeDisabled();
  await expect(page.getByRole('status', { name: 'Loading branches' })).toBeVisible();
  await expect(branches.getByRole('option', { name: 'main' })).toHaveCount(0);
  pending.resolve();
  await expect(branches).toHaveValue('stable');
  await branches.selectOption('feature/one');
  await page.getByLabel('Service name').fill('git-test');
  const panel = '**/api/ui/v1/panels/environments/1/new/git/';
  await page.route(panel, (route) => route.fulfill({ json: { url: '/apps/' } }));
  const submitted = page.waitForRequest(panel);
  await page.getByRole('button', { name: 'Save service' }).click();
  expect((await submitted).postDataJSON()).toMatchObject({
    connection: '2', repository: secondRepo.url, git_branch: 'feature/one', revision: 'HEAD',
  });
});

test('Django session powers React navigation and CSRF-protected writes', async ({ page }) => {
  await signIn(page);
  await page.getByRole('link', { name: 'Projects', exact: true }).click();
  await page.getByRole('link', { name: 'Example project' }).click();
  await page.getByRole('link', { name: 'Staging' }).click();
  await page.getByRole('link', { name: 'Add a resource' }).click();
  await expect(page.getByRole('link', { name: 'PostgreSQL' })).toBeVisible();

  await page.goto('/apps/1/');
  await expect(page.getByRole('heading', { name: 'demo-service' })).toBeVisible();
  await page.getByRole('button', { name: 'Switch to dark theme' }).click();
  await page.reload();
  await expect(page.getByRole('button', { name: 'Switch to light theme' })).toBeVisible();

  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Toggle navigation' }).click();
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'Projects', exact: true }).click();
  await page.getByRole('link', { name: 'New project' }).click();
  await page.getByRole('textbox', { name: 'Name' }).fill('Browser smoke');
  await page.getByRole('button', { name: 'Create' }).click();
  await expect(page.getByRole('heading', { name: 'Browser smoke', exact: true })).toBeVisible();
});

test('S3 connections open from the sidebar and survive a direct reload', async ({ page }) => {
  await signIn(page);
  await page.getByRole('navigation', { name: 'Primary' }).getByRole('link', { name: 'S3 connections' }).click();
  await expect(page).toHaveURL('/apps/backup-storage/');
  const [listing, reload] = await Promise.all([
    page.waitForResponse('**/api/ui/v1/backup-storage/'),
    page.reload(),
  ]);
  expect(reload?.status()).toBe(200);
  expect(listing.status()).toBe(200);
  await expect(page.getByRole('heading', { name: 'S3 connections', exact: true })).toBeVisible();

  await page.getByRole('link', { name: 'Add S3 connection' }).click();
  await expect(page).toHaveURL('/apps/backup-storage/new/');
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill('Browser test storage');
  await page.getByRole('textbox', { name: 'Bucket', exact: true }).fill('waggle-browser-test');
  await page.getByRole('textbox', { name: 'Access key ID', exact: true }).fill('test-id');
  await page.getByLabel('Secret access key', { exact: true }).fill('test-secret');
  await page.getByRole('button', { name: 'Add connection' }).click();
  await expect(page).toHaveURL('/apps/backup-storage/');
  await page.getByRole('link', { name: 'Browser test storage', exact: true }).click();
  await expect(page).toHaveURL(/\/apps\/backup-storage\/\d+\/edit\/$/);
  await expect(page.getByRole('textbox', { name: 'Bucket', exact: true })).toHaveValue('waggle-browser-test');
  await expect(page.getByLabel('Secret access key', { exact: true })).toHaveValue('');
});

test('staff can open the migrated management screens', async ({ page }) => {
  await signIn(page);

  const routes = [
    ['/apps/1/terminal/', 'Terminal'],
    ['/apps/1/files/', 'Container files'],
    ['/apps/2/backups/', 'Database backups'],
    ['/apps/git-integrations/', 'Git integrations'],
    ['/apps/connections/', 'Container registries'],
    ['/servers/add/', 'Add server'],
  ] as const;
  for (const [path, title] of routes) {
    const response = page.waitForResponse((item) => item.url().includes('/api/ui/v1/'));
    await page.goto(path);
    await expect(page.getByRole('heading', { name: title, exact: true })).toBeVisible();
    expect((await response).ok()).toBe(true);
  }
  await page.goto('/apps/2/backups/');
  await page.getByLabel('Backup schedule').selectOption('24');
  await page.getByRole('button', { name: 'Save schedule' }).click();
  await expect(page.getByText('Backup schedule saved.', { exact: true })).toBeVisible();
});

test('service creation, configuration, routing and administration use React panels', async ({ page }) => {
  await signIn(page);

  await page.goto('/apps/environments/1/new/registry/');
  await page.getByLabel('Service name').fill('react-created');
  await page.getByLabel('Source connection').selectOption({ label: 'Docker Hub (docker.io)' });
  await page.getByLabel('Image reference').fill('nginx:alpine');
  await expect(page.getByRole('heading', { name: 'Health checks', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Volumes', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Environment variables', exact: true })).toBeVisible();
  await page.getByRole('button', { name: 'Health checks' }).click();
  await page.getByLabel('Health check command').fill('true');
  await page.getByRole('button', { name: 'Health checks' }).click();
  await page.getByRole('button', { name: 'Environment variables' }).click();
  await page.getByRole('button', { name: 'Add variable', exact: true }).click();
  const variableDialog = page.getByRole('dialog');
  await variableDialog.getByLabel('Name').fill('APP_MODE');
  await variableDialog.getByRole('textbox', { name: 'Value', exact: true }).fill('staging');
  await page.getByRole('button', { name: 'Add variable', exact: true }).last().click();
  await page.getByRole('button', { name: 'Environment variables' }).click();
  await page.getByRole('button', { name: 'Volumes' }).click();
  await page.getByRole('button', { name: 'Add mount', exact: true }).click();
  await page.getByLabel('Volume name', { exact: true }).fill('data');
  await page.getByRole('textbox', { name: /Container path/ }).fill('/data');
  await page.getByRole('button', { name: 'Volumes' }).click();
  await page.getByRole('button', { name: 'Save service' }).click();
  await expect(page.getByRole('heading', { name: 'Environment variables', exact: true })).toBeVisible();
  await expect(page.getByText('APP_MODE', { exact: true })).toBeVisible();
  await page.getByRole('link', { name: 'Health checks', exact: true }).click();
  await expect(page.getByLabel('Health check command')).toHaveValue('true');
  await page.getByRole('link', { name: 'Volumes', exact: true }).click();
  await expect(page.getByLabel('Volume name')).toHaveValue('data');
  await page.getByLabel('Mount type').selectOption('tmpfs');
  await page.getByLabel('Size (MiB)').fill('64');
  await page.getByRole('button', { name: 'Save volumes' }).click();
  await page.reload();
  await expect(page.getByLabel('Mount type')).toHaveValue('tmpfs');
  await expect(page.getByLabel('Size (MiB)')).toHaveValue('64');
  await page.getByRole('button', { name: 'Remove mount' }).click();
  await page.getByRole('button', { name: 'Save volumes' }).click();
  await page.reload();
  await expect(page.getByText('No mounts configured.', { exact: false })).toBeVisible();

  await page.goto('/apps/1/edit/');
  await expect(page.getByLabel('Image reference')).toHaveValue('nginx:alpine');
  await page.getByLabel('Image reference').fill('nginx:stable');
  await page.getByRole('button', { name: 'Save service' }).click();
  await expect(page.getByRole('heading', { name: 'demo-service', exact: true })).toBeVisible();

  await page.goto('/apps/1/domains/');
  await page.getByLabel('Hostname').fill('preview.example.org');
  await page.getByRole('button', { name: 'Save domain' }).click();
  await expect(page.getByRole('link', { name: 'preview.example.org', exact: true })).toBeVisible();

  for (const [path, heading] of [
    ['/team/', 'Team access'], ['/audit/', 'Audit log'], ['/keys/', 'SSH keys'],
    ['/keys/add/', 'Add SSH key'], ['/upgrade/', 'Control plane'], ['/apps/notifications/', 'Notifications'],
  ] as const) {
    await page.goto(path);
    await expect(page.getByRole('heading', { name: heading, exact: true })).toBeVisible();
  }
});
