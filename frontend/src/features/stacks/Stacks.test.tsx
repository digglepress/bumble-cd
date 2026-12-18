// @vitest-environment jsdom
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { renderPage } from '@/test/render';

const field = {
  key: 'env.TOKEN', name: 'TOKEN', section: 'Environment variables', description: '', default: '',
  configurable: true, required: true, type: 'secret', options: [],
};
const definition = { kind: 'registry', image: '', sections: ['Service configuration', field.section],
  fields: [field], volumes: [], routes: [], dependency_required: false };
const stack = { id: 1, name: 'web-app', version: 2, description: 'A stack', kind: 'registry',
  count: 0, creator: 'owner', updated: '2026-10-23', people: [{ id: 4, username: 'alice' }], members: [],
  versions: [2, 1].map(number => ({ number, author: 'owner', notes: 'release', created: '2026-10-23', definition })) };
const result = { run: 3, stack: 1, version: 2, state: 'failed',
  instances: [{ id: 7, run: 3, service: 8, job: 9, state: 'failed', project: 'P', slug: 'one', environment: 'Dev', version: 2 }] };
const options = { databases: [], nodes: [], database: false, dependencies: [], connections: [], canDeploy: true,
  environments: [{ id: 5, name: 'Dev', project: 'P', project_id: 2 }] };
const preview = { slug: 'one', project: 'P', environment: 'Dev', revision: '', image: '', node: '', database: '',
  dependency: null, username: '', warnings: ['Host volume'], mounts: [], domains: [], connections: [],
  parameters: [{ key: field.key, name: field.name, value: '••••••', overridden: true }] };

function start(path: string, stackPermissions = ['view', 'create', 'change', 'use', 'manage_access', 'delete']) {
  const writes: Array<{ path: string; method: string; body: unknown }> = [];
  const responses: Record<string, unknown> = {
    'stacks/': { stacks: [stack] }, 'stacks/1/': stack, 'services/9/stacks/': { name: 'web', definition },
    'stacks/1/options/': options, 'stacks/1/instances/': result,
    'stacks/1/plan/': { run: 3, deploy: true, expires: '2026-12-31', preview: [preview] },
    'stacks/1/apply/': result, 'stack-runs/3/': result,
  };
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (!url.includes('/api/ui/v1/')) return Response.json({
      screen: 'stacks', id: null, csrf: 'test', username: 'operator', staff: true, superuser: false,
      version: 'dev', login: '/login/', logout: '/logout/', stackPermissions,
    });
    const path = url.replace('/api/ui/v1/', '');
    if (init.method !== 'GET') {
      writes.push({ path, method: init.method!, body: JSON.parse(String(init.body)) });
      if (init.method === 'DELETE') return Response.json({ deleted: true });
      if (!/plan|apply|stack-runs/.test(path)) return Response.json({ id: 1, version: 2 });
    }
    return Response.json(responses[path] ?? {});
  }));
  renderPage(path, { screen: 'stacks', stackPermissions });
  return { user: userEvent.setup(), writes };
}
const click = async (user: ReturnType<typeof userEvent.setup>, name: string | RegExp) =>
  user.click(await screen.findByRole('button', { name }));

it('filters stacks and hides write controls without a grant', async () => {
  const { user } = start('/stacks/', ['view']);
  await screen.findByText(stack.name);
  expect(screen.queryByText('Create services')).not.toBeInTheDocument();
  await user.type(screen.getByLabelText('Search stacks'), 'nonexistent');
  await screen.findByText('No matching stacks');
  await user.clear(screen.getByLabelText('Search stacks'));
  await user.click(screen.getByText('View Stack'));
  await screen.findByRole('button', { name: 'Versions' });
  expect(screen.queryByText('Delete Stack')).not.toBeInTheDocument();
});

it('excludes a section during capture and writes a revision on edit', async () => {
  const { user, writes } = start('/stacks/save/9/');
  await user.click(await screen.findByRole('checkbox', { name: field.section }));
  await click(user, 'Save Stack');
  expect(writes[0]).toMatchObject({ path: 'services/9/stacks/', body: { fields: [], name: 'web' } });
  await click(user, 'Edit Stack');
  await user.type(await screen.findByLabelText('Version notes'), 'New revision');
  await click(user, 'Save new version');
  expect(writes[1]).toMatchObject({ path: 'stacks/1/versions/', body: { revision: 2, notes: 'New revision' } });
});

it('restores an earlier revision, manages access, duplicates and confirms deletion', async () => {
  const { user, writes } = start('/stacks/1/');
  await click(user, /Version 1/);
  await click(user, 'Restore version 1');
  expect(writes[0]?.body).toMatchObject({ revision: 2, restore: 1 });
  await click(user, 'Manage access');
  await user.click(screen.getByLabelText('alice'));
  await click(user, 'Save access');
  expect(writes[1]).toMatchObject({ method: 'PATCH', body: { members: [4] } });
  await click(user, 'Duplicate Stack');
  await click(user, 'Save copy');
  expect(writes[2]?.body).toMatchObject({ duplicate: 1, name: 'web-app copy' });
  await click(user, 'Delete Stack');
  expect(writes).toHaveLength(3);
  await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Delete Stack' }));
  await waitFor(() => expect(writes[3]?.method).toBe('DELETE'));
});

it('prefills the catalog target, never duplicates secrets, reviews a masked plan, applies once and retries one failure', async () => {
  const { user, writes } = start('/stacks/1/create/?environment=5');
  await click(user, 'Configure services');
  expect(screen.getByLabelText(/Project/)).toHaveValue('2');
  expect(screen.getByLabelText(/Deploy after creation/)).toBeChecked();
  fireEvent.change(screen.getByLabelText(/Service name/), { target: { value: 'one' } });
  await click(user, 'Generate plan');
  await screen.findByText(/Enter TOKEN/);
  fireEvent.change(await screen.findByLabelText(/TOKEN/), { target: { value: 'secret' } });
  await click(user, 'Duplicate');
  expect(screen.getAllByLabelText(/TOKEN/)[1]).toHaveValue('');
  await user.click(screen.getAllByRole('button', { name: 'Remove' })[1]!);
  await click(user, 'Add service');
  await user.click(screen.getAllByRole('button', { name: 'Remove' })[1]!);
  await click(user, 'Generate plan');
  await screen.findByText('••••••');
  expect(document.body.textContent).not.toContain('secret');
  expect(writes[0]?.body).toMatchObject({ deploy: true, instances: [{ environment: 5, values: { 'env.TOKEN': 'secret' } }] });
  await click(user, 'Continue to apply');
  expect(writes).toHaveLength(1);
  await click(user, 'Apply plan');
  expect(writes[1]?.body).toEqual({ run: 3 });
  await click(user, 'Retry');
  expect(writes[2]).toMatchObject({ path: 'stack-runs/3/', body: { retry: 7 } });
}, 15000);
