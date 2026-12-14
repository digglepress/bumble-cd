// @vitest-environment jsdom
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

function openVariables() {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json({
    name: 'api', version: '1', variables: 'TOKEN=demo-value',
    items: [{ name: 'TOKEN', value: 'demo-value', value_type: 'single', interpolation: 'literal', buildtime: false, runtime: true }],
  })));
  renderPage('/apps/1/variables/', { screen: 'variables', id: 1 });
  return userEvent.setup();
}

it('masks a variable until it is revealed', async () => {
  const user = openVariables();
  await screen.findByText('TOKEN');
  expect(screen.queryByText('demo-value')).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Show value' }));
  expect(screen.getByText('demo-value')).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Hide value' }));
  expect(screen.queryByText('demo-value')).not.toBeInTheDocument();
});

it('displays every variable in the dotenv editor', async () => {
  const user = openVariables();
  await user.selectOptions(await screen.findByRole('combobox', { name: 'Environment variable view' }), 'editor');
  expect(screen.getByLabelText('.env editor')).toHaveValue('TOKEN=demo-value');
});

it('splits pasted assignments without losing equals signs', async () => {
  const user = openVariables();
  await user.click(await screen.findByRole('button', { name: 'Add variable' }));
  await user.click(within(screen.getByRole('dialog')).getByRole('textbox', { name: /^Name/ }));
  await user.paste('COLOR=blue\nURL=https://example.org?a=b');
  expect(await screen.findByText('COLOR')).toBeVisible();
  const row = screen.getByRole('row', { name: /URL/ });
  await user.click(within(row).getByRole('button', { name: 'Show value' }));
  expect(within(row).getByText('https://example.org?a=b')).toBeVisible();
});

it('refuses duplicate variables', async () => {
  const user = openVariables();
  await user.click(await screen.findByRole('button', { name: 'Add variable' }));
  const modal = within(screen.getByRole('dialog'));
  await user.type(modal.getByRole('textbox', { name: /^Name/ }), 'TOKEN');
  await user.type(modal.getByRole('textbox', { name: /^Value/ }), 'test');
  await user.click(modal.getByRole('button', { name: 'Add variable' }));
  expect(modal.getByText('Each variable name must be unique.')).toBeVisible();
});

it('submits the current version when removing a variable', async () => {
  const user = openVariables();
  await user.click(await screen.findByRole('button', { name: 'Delete variable' }));
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({ message: 'Saved changes', version: '2' }));
  await user.click(screen.getByRole('button', { name: 'Save variables' }));
  expect(await screen.findByText('Saved changes')).toBeVisible();
  const call = vi.mocked(fetch).mock.calls.at(-1)!;
  expect(JSON.parse(String(call[1]?.body))).toEqual({ items: [], version: '1' });
});

it('changes a named volume to a read-only bind mount and sends only the relevant fields', async () => {
  const user = userEvent.setup();
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json({
    name: 'app', version: '7', max_mounts: 2,
    mounts: [{ type: 'volume', name: 'cache', target: '/cache', read_only: false }],
  })).mockResolvedValueOnce(Response.json({ version: '8', message: 'Mounts saved' }));
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/1/volumes/', { screen: 'volumes', id: 1 });
  await user.selectOptions(await screen.findByRole('combobox', { name: 'Mount type' }), 'bind');
  await user.type(screen.getByLabelText(/Host path/), '/srv/cache');
  await user.click(screen.getByRole('checkbox', { name: 'Read-only' }));
  await user.click(screen.getByRole('button', { name: 'Save volumes' }));
  expect(await screen.findByText('Mounts saved')).toBeVisible();
  expect(JSON.parse(fetcher.mock.calls.at(-1)![1].body)).toEqual({
    version: '7', mounts: [{ type: 'bind', source: '/srv/cache', target: '/cache', read_only: true }],
  });
});

it('leaves drafts recoverable if the version changed on the server', async () => {
  const user = openVariables();
  await user.click(await screen.findByRole('button', { name: 'Delete variable' }));
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({ error: 'This service has changed.' }, { status: 409 }));
  await user.click(screen.getByRole('button', { name: 'Save variables' }));
  expect(await screen.findByText('This service has changed.')).toBeVisible();
  expect(screen.queryByText('TOKEN')).not.toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save variables' })).toBeEnabled();
});
