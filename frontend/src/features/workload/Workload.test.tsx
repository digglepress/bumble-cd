// @vitest-environment jsdom
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { createStep } from './contract';
import { renderPage } from '@/test/render';

function load(fail = false) {
  const data = {
    name: 'api', revision: 1, pending: false, volumes: ['/srv/shared'],
    choices: [{ id: 5, slug: 'db', runtime__state: 'healthy' }],
    config: { dependencies: [], timeout: 300, steps: [{ ...createStep('companion'), name: 'cache' }] },
    live: [{ name: 'cache', address: 'bumblecd-aux-4-cache', running: 1, desired: 1 }],
  };
  const fetcher = vi.fn(async (url: string, options: RequestInit) => {
    if (options.method === 'POST') return fail
      ? Response.json({ detail: 'Another operator edited this workload.' }, { status: 409 })
      : Response.json({ message: 'Saved' });
    return Response.json(url.endsWith('/logs/') ? { output: 'cache started' } : data);
  });
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/workload/', { screen: 'workload', id: 4 });
  return fetcher;
}

it('edits a workload and keeps ordered init steps before companions', async () => {
  const user = userEvent.setup();
  const fetcher = load();
  await user.selectOptions(await screen.findByRole('combobox', { name: 'Add dependency' }), '5');
  await user.selectOptions(screen.getByRole('combobox', { name: 'Step type' }), 'init');
  await user.click(screen.getByRole('button', { name: 'Add step' }));
  await user.type(screen.getAllByRole('textbox', { name: /^Name/ })[0]!, 'setup');
  await user.type(screen.getAllByRole('textbox', { name: /^Command/ })[0]!, 'mkdir -p /tmp/files');
  await user.click(screen.getByRole('button', { name: 'Save workload' }));
  await waitFor(() => expect(fetcher.mock.calls.some(([, opts]) => opts.method === 'POST')).toBe(true));
  const body = JSON.parse(String(fetcher.mock.calls.find(([, opts]) => opts.method === 'POST')?.[1].body));
  expect(body).toMatchObject({
    revision: 1, dependencies: [{ service: 5, condition: 'healthy' }],
    steps: [{ name: 'setup', phase: 'init', inherit_env: false }, { name: 'cache', phase: 'companion' }],
  });
});

it('loads logs separately and preserves draft changes on conflict', async () => {
  const user = userEvent.setup();
  load(true);
  await user.click(await screen.findByRole('button', { name: 'View logs' }));
  expect(await screen.findByText(/cache started/)).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Remove step' }));
  await user.click(screen.getByRole('button', { name: 'Save workload' }));
  expect(await screen.findByText(/Another operator/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Remove step' })).toBeNull();
});
