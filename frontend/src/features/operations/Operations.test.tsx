// @vitest-environment jsdom
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

function setup() {
  const changes: object[] = [];
  const data = {
    ha: false, kubernetes: false, services: [{ id: 9, name: 'Test API' }], projects: [],
    environments: [{ id: 2, name: 'Testing' }], nodes: [{ id: 'n1', name: 'Worker' }], drivers: ['local'],
    settings: [], connections: [], volumes: [], stacks: [],
    rollouts: [{ id: 1, application_id: 9, baseline_id: 7, candidate_id: 8, state: 'ready',
      message: 'Healthy', weight: 0, requested: 0, finished: false }],
  };
  vi.stubGlobal('fetch', vi.fn(async (_url: string, options: RequestInit) => {
    if (options.method === 'POST') {
      changes.push(JSON.parse(String(options.body)));
      return Response.json({ message: 'Saved.' });
    }
    return Response.json(data);
  }));
  renderPage('/operations/', { screen: 'operations', owner: true });
  return { user: userEvent.setup(), changes };
}

it('hides the secret immediately after saving and sends an explicit scope', async () => {
  const { user, changes } = setup();
  await user.type(await screen.findByPlaceholderText('API_TOKEN'), 'KEY');
  await user.selectOptions(screen.getByLabelText(/Scope/), 'environment:2');
  await user.type(screen.getByPlaceholderText('Enter a new value'), 'sample');
  await user.click(screen.getByRole('button', { name: 'Save value' }));
  await screen.findByText('Saved.');
  expect(changes).toEqual([{ section: 'settings', action: 'create', scope: 'environment:2', name: 'KEY', value: 'sample', secret: true }]);
  expect(screen.queryByDisplayValue('sample')).toBeNull();
});

it('creates retained volumes on a specific storage node', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: 'Volumes' }));
  await user.type(screen.getByPlaceholderText('uploads'), 'images');
  await user.selectOptions(screen.getByLabelText(/Node/), 'n1');
  await user.selectOptions(screen.getByLabelText(/Driver/), 'local');
  await user.click(screen.getByRole('button', { name: 'Create volume' }));
  await screen.findByText('Saved.');
  expect(changes).toEqual([{ section: 'volumes', action: 'create', name: 'images', driver: 'local', node: 'n1' }]);
});

it('requires confirmation for promotion and sends numeric traffic weights', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: 'Staged deployments' }));
  await user.selectOptions(screen.getByLabelText(/Candidate traffic/), '25');
  await user.click(screen.getByRole('button', { name: 'Shift traffic' }));
  await screen.findByText('Saved.');
  await user.click(screen.getByRole('button', { name: 'Promote' }));
  expect(changes).toEqual([{ section: 'rollouts', action: 'traffic', id: 1, weight: 25 }]);
  await user.click(await screen.findByRole('button', { name: 'Confirm' }));
  expect(changes.at(-1)).toEqual({ section: 'rollouts', action: 'promote', id: 1 });
});
