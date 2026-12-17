// @vitest-environment jsdom
import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { renderPage } from '@/test/render';

function manager(engine: string, actions: { name: string; group: string; fields: string[]; title: string; confirm?: boolean }[], results: unknown[] = []) {
  const data = {
    name: 'fixture', engine, manager: engine, owner: false, members: [], assigned: [],
    outdated: false, actions: actions.map(action => ({ confirm: false, ...action })),
  };
  const replies = [data, ...results];
  const fetcher = vi.fn().mockImplementation(() => Promise.resolve(Response.json(replies.shift())));
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/manage/', { screen: 'manage', id: 4 });
  return fetcher;
}

it('keeps owner controls and ungranted management operations hidden', async () => {
  manager('redis', []);
  await screen.findByText(/No management operations/);
  expect(screen.queryByRole('button', { name: 'Member access' })).toBeNull();
  expect(screen.queryByRole('button', { name: 'Delete key' })).toBeNull();
});

it('validates JSON before submitting a document and sends only fields of the chosen action', async () => {
  const user = userEvent.setup();
  const fetcher = manager('mongodb', [
    { name: 'insert', group: 'Documents', title: 'Insert', fields: ['database', 'collection', 'values'] },
  ], [{ message: 'Document inserted' }]);
  const field = await screen.findByLabelText('Values');
  await user.type(screen.getByLabelText('Database'), 'warehouse');
  await user.type(screen.getByLabelText('Collection'), 'stock');
  fireEvent.change(field, { target: { value: 'broken' } });
  const submit = screen.getAllByRole('button', { name: 'Insert' }).at(-1)!;
  await user.click(submit);
  expect(await screen.findByText(/Enter a non-empty JSON object/)).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
  fireEvent.change(field, { target: { value: '{"count":2}' } });
  await user.click(submit);
  await screen.findByText('Document inserted');
  expect(JSON.parse(fetcher.mock.calls[1]![1].body)).toMatchObject({
    action: 'insert', database: 'warehouse', collection: 'stock', values: '{"count":2}',
  });
});

it('opens folders and follows the object cursor while preserving the bucket and prefix', async () => {
  const user = userEvent.setup();
  const fetcher = manager('storage', [
    { name: 'objects', group: 'Object browser', title: 'Browse', fields: ['bucket', 'prefix'] },
  ], [
    { rows: [{ key: 'photos/', type: 'Folder' }] },
    { rows: [{ key: 'photos/a', type: 'Object' }], next: 'next-token' },
    { rows: [{ key: 'photos/b', type: 'Object' }] },
  ]);
  await user.type(await screen.findByLabelText('Bucket'), 'archive');
  await user.click(screen.getAllByRole('button', { name: 'Browse' }).at(-1)!);
  await user.click(await screen.findByRole('button', { name: 'Open folder' }));
  await user.click(await screen.findByRole('button', { name: 'Next page' }));
  await screen.findByText('photos/b');
  expect(JSON.parse(fetcher.mock.calls[3]![1].body)).toMatchObject({
    action: 'objects', bucket: 'archive', prefix: 'photos/', cursor: 'next-token',
  });
});

it('invalidates confirmation when a destructive target changes', async () => {
  const user = userEvent.setup();
  const fetcher = manager('redis', [
    { name: 'delete', group: 'Keys', title: 'Delete key', fields: ['key'], confirm: true },
  ]);
  await user.type(await screen.findByLabelText('Key'), 'one');
  await user.type(screen.getByLabelText('Type fixture to confirm'), 'fixture');
  const submit = screen.getAllByRole('button', { name: 'Delete key' }).at(-1)!;
  expect(submit).toBeEnabled();
  await user.type(screen.getByLabelText('Key'), '-new');
  await waitFor(() => expect(submit).toBeDisabled());
  expect(fetcher).toHaveBeenCalledTimes(1);
});
