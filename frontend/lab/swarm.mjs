// Run only against the isolated, loopback-bound deploy/lab.sh fixture.
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import { once } from 'node:events';
import { pipeline } from 'node:stream/promises';
import { randomBytes } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { chromium, expect } from '@playwright/test';

const name = process.env.WAGGLE_LAB_NAME || 'waggle-qa';
assert.match(name, /^[a-z][a-z0-9-]{0,31}$/);
const manager = name + '-manager';
const port = Number(process.env.WAGGLE_LAB_PORT || 8088);
const baseURL = 'http://127.0.0.1:' + port;
const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8', timeout: 60000, stdio: ['ignore', 'pipe', 'pipe'] }).trim();
const engine = (...args) => docker('exec', manager, 'docker', ...args);
const endpoint = process.env.DOCKER_HOST || docker('context', 'inspect', '--format', '{{.Endpoints.docker.Host}}');
assert.match(endpoint, /^(unix|npipe):/);
for (const node of [manager, name + '-worker-1', name + '-worker-2']) {
  const info = JSON.parse(docker('inspect', node))[0];
  assert.equal(info.Config.Labels['io.waggle.lab'], name);
  assert.equal(info.Config.Image, 'docker:28.5.2-dind');
}
assert.equal(docker('port', manager, '8000/tcp'), '127.0.0.1:' + port);
assert.equal(engine('node', 'ls', '--format', '{{.Status}}').split('\n').filter(status => status === 'Ready').length, 3);
// Cache the exact test images in the isolated engines even if the workers
// cannot pull from Docker Hub directly. Stream image archives in binary mode.
async function cacheImage(image, nodes) {
  for (const node of nodes) {
    if (docker('exec', node, 'docker', 'image', 'ls', '-q', image)) continue;
    if (!docker('image', 'ls', '-q', image)) {
      execFileSync('docker', ['pull', image], { stdio: 'inherit', timeout: 300000 });
    }
    const save = spawn('docker', ['image', 'save', image], { stdio: ['ignore', 'pipe', 'inherit'] });
    const load = spawn('docker', ['exec', '-i', node, 'docker', 'image', 'load'], { stdio: ['pipe', 'inherit', 'inherit'] });
    const [[saved], [loaded]] = await Promise.all([
      once(save, 'exit'), once(load, 'exit'), pipeline(save.stdout, load.stdin),
    ]);
    assert.equal(saved, 0);
    assert.equal(loaded, 0);
  }
}

async function withManagerActive(action) {
  const previous = engine('node', 'inspect', manager, '--format', '{{.Spec.Availability}}');
  if (previous === 'active') return action();
  assert.equal(previous, 'drain');
  engine('node', 'update', '--availability', 'active', manager);
  try {
    return await action();
  } finally {
    engine('node', 'update', '--availability', previous, manager);
  }
}

const workers = [name + '-worker-1', name + '-worker-2'];
await cacheImage('traefik/whoami:v1.11', workers);
await cacheImage('postgres:17', [manager, workers[1]]);
await cacheImage('traefik:v3.6', [manager]);
if (!engine('ps', '--filter', 'name=^/qa-ingress$', '-q')) {
  await withManagerActive(async () => {
    await delay(3000);
    engine('run', '--rm', '-d', '--name', 'qa-ingress', '--network', 'paas_proxy',
      '-p', '127.0.0.1:8880:80', '-v', '/var/run/docker.sock:/var/run/docker.sock:ro', 'traefik:v3.6',
      '--providers.swarm.endpoint=unix:///var/run/docker.sock', '--providers.swarm.exposedbydefault=false',
      '--providers.swarm.refreshSeconds=2s', '--entrypoints.web.address=:80');
  });
}

const run = randomBytes(4).toString('hex');
const browser = await chromium.launch({ channel: process.env.WAGGLE_BROWSER_CHANNEL });
const page = await browser.newPage({ baseURL, viewport: { width: 1600, height: 1000 } });
const errors = [];
page.on('pageerror', error => errors.push(error.message));
let csrf;

async function api(path, data) {
  let response;
  try {
    response = await page.request.fetch('/api/ui/v1/' + path, {
      method: data ? 'POST' : 'GET', data, headers: { 'X-CSRFToken': csrf },
      // A closed keep-alive connection can reset a poll. Never replay writes.
      maxRetries: data ? 0 : 3,
    });
  } catch (error) {
    // Playwright's raw request log may include session cookies.
    throw new Error(path + ' request failed (' + (error.code || error.name) + ')');
  }
  if (!response.ok()) {
    const body = await response.json().catch(() => ({}));
    throw new Error(path + ' HTTP ' + response.status() + ' ' + JSON.stringify(body.error || body.detail || body.errors || body.sections?.[0]?.errors));
  }
  return response.json();
}

async function until(label, check, timeout = 150000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    const result = await check();
    if (result) {
      console.log('OK', label);
      return result;
    }
    await delay(2000);
  }
  throw new Error('Timed out waiting for ' + label);
}

async function waitForDeployment(id, job) {
  return until('service ' + id + ' deployment ' + job, async () => {
    const current = await api('services/' + id + '/deployments/' + job + '/');
    if (current.state === 'failed') throw new Error(current.error);
    return current.state === 'submitted';
  });
}

async function lifecycle(id, operation) {
  const result = await api('services/' + id + '/actions/', { operation });
  await waitForDeployment(id, result.deployment.id);
}

async function route(host, present = true) {
  await until('routing ' + host, async () => {
    try {
      const body = docker('exec', manager, 'wget', '-qO-', '-T', '5', '--header', 'Host: ' + host, 'http://127.0.0.1:8880/');
      return present && body.includes('Hostname:');
    } catch (error) {
      return !present && error.stderr?.includes('404');
    }
  }, 45000);
}

async function backup(id, action, options = {}) {
  const path = 'services/' + id + '/backups/';
  await api(path, { action, ...options });
  return until('postgres ' + action, async () => {
    const record = (await api(path)).runs[0];
    if (!record || record.id === options.source) return false;
    if (record?.state === 'failed') throw new Error(record.error);
    return record?.state === 'ready' && record;
  });
}

async function storageBackup(env, id, sql, provider) {
  const node = engine('node', 'inspect', workers[0], '--format', '{{.ID}}');
  const catalog = await api('environments/' + env + '/catalog/');
  const template = catalog.templates.find(item => item.key === provider);
  await cacheImage(template.image, [workers[0]]);
  const created = await api('environments/' + env + '/install/', {
    template: provider, slug: provider + '-' + run, node,
  });
  await waitForDeployment(created.id, created.job);
  const path = 'services/' + created.id + '/manage/storage/';
  const bucket = 'archive-' + provider + '-' + run;
  await api(path, { action: 'create_bucket', bucket });
  await api(path, { action: 'backup', bucket });
  const dest = (await api('backup-storage/')).find(item => item.bucket === bucket);
  assert.ok(dest?.configured);
  const backups = 'services/' + id + '/backups/';
  await api(backups, { action: 'schedule', storage_id: dest.id, interval: 0 });
  const source = await backup(id, 'backup');
  assert.equal(source.destination, dest.name);
  // Force the restore to fetch the object, keeping the test's original archive.
  const web = engine('ps', '-q', '--filter', 'label=com.docker.compose.service=web');
  const file = '/var/lib/waggle/database-backups/' + id + '-' + source.id + '.dump';
  engine('exec', web, 'mv', file, file + '.local');
  const target = 'restore_' + provider;
  await backup(id, 'restore', { target, source: source.id });
  assert.equal(await sql(target, 'SELECT sum(id) FROM probe'), '42');
  await api(backups, { action: 'schedule', storage_id: null, interval: 0 });
  await lifecycle(created.id, 'stop');
  console.log('OK ' + provider + ' private S3 backup and remote recovery');
}

async function stackBatch(id, instances, deploy = true) {
  const stack = await api('services/' + id + '/stacks/', { name: 'stack-' + run + '-' + id });
  const path = 'stacks/' + stack.id + '/';
  const review = await api(path + 'plan/', { version: stack.version, deploy, instances });
  const applied = await api(path + 'apply/', { run: review.run });
  const repeat = await api(path + 'apply/', { run: review.run });
  assert.deepEqual(repeat.instances.map(i => i.service), applied.instances.map(i => i.service));
  return applied;
}

async function stackDeployment(id, environment) {
  const hostname = 'stack-' + run + '.example.org';
  const batch = await stackBatch(id, [
    { environment, slug: 'copy-' + run, domains: [{ hostname }], values: { replicas: 1 } },
    { environment, slug: 'broken-' + run, values: { replicas: 1, container_entrypoint: '["/missing-program"]' } },
  ]);
  const [healthy, broken] = batch.instances;
  await waitForDeployment(healthy.service, healthy.job);
  await route(hostname);
  const volume = (pk, slug) => engine('service', 'inspect', 'waggle-service-' + pk + '-' + slug,
    '--format', '{{(index .Spec.TaskTemplate.ContainerSpec.Mounts 0).Source}}');
  assert.notEqual(volume(id, 'web-' + run), volume(healthy.service, healthy.slug));
  const partial = await until('one failed deployment, one healthy service', async () => {
    const result = await api('stack-runs/' + batch.run + '/');
    return result.state === 'partial' && result;
  }, 420000);
  assert.equal(partial.instances.find(i => i.service === broken.service).state, 'failed');
  await route(hostname);
  await lifecycle(broken.service, 'stop');
  await lifecycle(healthy.service, 'stop');
}

async function database(env) {
  const node = engine('node', 'inspect', name + '-worker-2', '--format', '{{.ID}}');
  const created = await api('panels/environments/' + env + '/databases/postgres/', {
    slug: 'pg-' + run, node, username: 'waggle', database: 'waggle',
  });
  const id = created.url.split('/')[2];
  const copies = await stackBatch(id, ['first', 'second'].map(prefix => ({
    environment: env, slug: prefix + '-' + run, node,
  })), false);
  const ids = [Number(id), ...copies.instances.map(i => i.service)];
  const control = engine('ps', '-q', '--filter', 'label=com.docker.compose.service=web');
  engine('exec', control, 'python', 'manage.py', 'shell', '-c',
    'from apps.deployments.models import Application; assert len({a.environment["POSTGRES_PASSWORD"] for a in Application.objects.filter(pk__in=' +
    JSON.stringify(ids) + ')}) == 3');
  console.log('OK independent generated PostgreSQL credentials');
  await lifecycle(id, 'deploy');
  const service = 'services/' + id + '/';
  const task = await until('database replica', async () => (await api(service + 'terminal/')).replicas[0]?.id);
  const terminal = async command => {
    const reply = await api(service + 'terminal/', { task, command });
    assert.equal(reply.exit_code, 0);
    return reply.output.trim();
  };
  const files = await api(service + 'files/', { action: 'list', path: '/', task });
  assert.ok(files.entries.some(item => item.name === 'etc'));
  const preview = await api(service + 'files/', { action: 'preview', path: '/etc/hosts', task });
  assert.match(preview.text, /localhost/);
  const sql = (database, query) => terminal('psql -U waggle -d ' + database + ' -Atc "' + query + '"');
  await sql('waggle', 'CREATE TABLE probe (id int PRIMARY KEY); INSERT INTO probe VALUES (42)');
  // Compose runs on the bridge while the manager is drained. Attach during this test only.
  const web = engine('ps', '-q', '--filter', 'label=com.docker.compose.service=web');
  engine('network', 'connect', 'paas_proxy', web);
  try {
    const metadata = await api(service + 'manage/');
    assert.equal(metadata.manager, 'sql');
    const query = (action, input = {}) => api(service + 'manage/sql/', { action, database: 'waggle', table: 'probe', ...input });
    const sample = await query('rows');
    assert.deepEqual(sample.primary, ['id']);
    assert.equal(sample.rows[0].id, 42);
    await query('insert', { values: '{"id":91}' });
    await query('delete', { identity: '{"id":91}', confirm: 'pg-' + run });
    assert.equal((await query('rows')).rows.length, 1);
    console.log('OK managed PostgreSQL over the private overlay');
    const worker = engine('ps', '-q', '--filter', 'label=com.docker.compose.service=worker');
    engine('network', 'connect', 'paas_proxy', worker);
    try {
      for (const provider of ['garage', 'silo']) await storageBackup(env, id, sql, provider);
    } finally {
      engine('network', 'disconnect', 'paas_proxy', worker);
    }
  } finally {
    engine('network', 'disconnect', 'paas_proxy', web);
  }
  const source = await backup(id, 'backup');
  assert.ok(source.size > 0);
  assert.equal((await page.request.get(source.download)).status(), 200);
  await sql('waggle', 'INSERT INTO probe VALUES (7)');
  await backup(id, 'restore', { target: 'recovered', source: source.id });
  assert.equal(await sql('recovered', 'SELECT sum(id) FROM probe'), '42');
  assert.equal(await sql('waggle', 'SELECT sum(id) FROM probe'), '49');
  await page.goto('/apps/' + id + '/backups/');
  await expect(page.getByRole('heading', { level: 1 })).toContainText(/backup/i);
  console.log('OK restored data, original unchanged, files and terminal');
  await lifecycle(id, 'stop');
}

try {
  await page.goto('/login/');
  await page.locator('[name=username]').fill('admin');
  await page.locator('[name=password]').fill(docker('exec', manager, 'cat', '/var/lib/waggle-lab/admin-password'));
  await page.getByRole('button', { name: 'Sign in' }).click();
  await expect(page.getByRole('heading', { name: 'Dashboard', exact: true })).toBeVisible();
  csrf = await page.evaluate(() => JSON.parse(document.getElementById('waggle-bootstrap').textContent).csrf);
  const cluster = await api('cluster/');
  assert.equal(cluster.nodes.filter(node => node.state === 'ready').length, 3);
  const project = await api('projects/', { name: 'Lab ' + run });
  const [workspace] = await api('projects/' + project.url.split('/')[3] + '/');
  const env = workspace.environments.find(item => item.name === 'Testing').id;
  console.log('OK lab project', project.url, 'Testing', env);
  const registry = (await api('registries/')).find(item => item.host === 'docker.io') ||
    await api('registries/', { name: 'Lab Docker Hub', host: 'docker.io' });
  const created = await api('panels/environments/' + env + '/new/registry/', {
    slug: 'web-' + run, connection: String(registry.id), image: 'traefik/whoami:v1.11', port: '80', replicas: '2',
    'mounts-TOTAL_FORMS': '1', 'mounts-INITIAL_FORMS': '0', 'mounts-0-type': 'volume',
    'mounts-0-name': 'cache', 'mounts-0-target': '/stack-cache',
  });
  const id = created.url.split('/')[2];
  await lifecycle(id, 'deploy');
  const service = 'services/' + id + '/';
  const hosts = ['qa-' + run + '.example.org', 'www.qa-' + run + '.example.org'];
  for (const hostname of hosts) {
    await api('panels/' + service + 'domains/', { hostname });
    await waitForDeployment(id, (await api(service)).latest_deployment.id);
  }
  await route(hosts[0]);
  await route(hosts[1]);
  await stackDeployment(id, env);
  await route(hosts[0]);
  await route('unregistered-' + run + '.example.org', false);
  await page.goto('/apps/' + id + '/');
  for (const host of hosts) await expect(page.getByRole('link', { name: 'Open ' + host })).toBeVisible();
  await lifecycle(id, 'restart');
  await lifecycle(id, 'stop');
  assert.equal((await api(service)).live.desired, 0);
  // The backup client runs on the lab manager and joins the attachable overlay.
  await withManagerActive(() => database(env));
  assert.deepEqual(errors, []);
  console.log('Passed the three-node Swarm workflow.');
} finally {
  await browser.close();
}
