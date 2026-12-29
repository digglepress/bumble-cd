// @vitest-environment jsdom
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

function setup(stacks: object[] = []) {
  const changes: object[] = [];
  const data = {
    ha: false, kubernetes: false, services: [{ id: 9, name: 'Test API' }], projects: [],
    environments: [{ id: 2, name: 'Testing' }], nodes: [{ id: 'n1', name: 'Worker' }], drivers: ['local'],
    settings: [], connections: [{ id: 12, name: 'Hub', host: 'docker.io', kind: 'registry' }], volumes: [], stacks,
    clusters: [{ name: 'sales', engine: 'PostgreSQL', revision: 2, state: 'healthy', checked: null, fresh: true,
      message: '', members: [{ name: 'pg-1', role: 'Replica', healthy: true, status: 'streaming', lag: '0 MB', action: 'promote' }] }],
    rollouts: [{ id: 1, application_id: 9, baseline_id: 7, candidate_id: 8, state: 'ready',
      message: 'Healthy', weight: 0, requested: 0, finished: false }],
  };
  vi.stubGlobal('fetch', vi.fn(async (_url: string, options: RequestInit) => {
    if (options.method === 'POST') {
      changes.push(JSON.parse(String(options.body)));
      const body = JSON.parse(String(options.body));
      if (body.report === 'kubernetes') return Response.json(body.pod ? { log: 'startup completed' } : {
        metrics: { readyReplicas: 1 }, pods: [{ name: 'api-3', phase: 'Running', restarts: 2 }], more: false,
        events: [{ reason: 'Scheduled', level: 'Normal', time: '2026-01-01T12:00:00Z' }],
      });
      return Response.json({ message: 'Saved.' });
    }
    return Response.json(data);
  }));
  renderPage('/operations/', { screen: 'operations', owner: true });
  return { user: userEvent.setup(), changes };
}

it('inspects an applied Kubernetes workload and clears pod logs on close', async () => {
  const { user, changes } = setup([{ id: 11, name: 'backend', scope: 2, target: 'kubernetes:east',
    plan: 3, applied: true, message: '', repository: '', revision: '', automatic: false, checked: null,
    preview: [{ name: 'api', image: 'test', action: 'Apply', replicas: 1, domains: [] }], deployments: [] }]);
  await user.click(await screen.findByRole('button', { name: 'Stack plans' }, { timeout: 3000 }));
  await user.click(await screen.findByRole('button', { name: 'Inspect api' }));
  await screen.findByText(/Normal · Scheduled/);
  await user.click(screen.getByRole('button', { name: 'Logs for api-3' }));
  await screen.findByDisplayValue('startup completed');
  expect(changes.at(-1)).toEqual({ report: 'kubernetes', fleet: 11, service: 'api', pod: 'api-3' });
  await user.click(screen.getByRole('button', { name: 'Close' }));
  expect(screen.queryByDisplayValue('startup completed')).toBeNull();
});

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

it('requires a confirmed target and cluster revision before promotion', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: 'Database HA' }));
  await user.click(screen.getByRole('button', { name: 'Promote replica' }));
  expect(changes).toEqual([]);
  await user.click(await screen.findByRole('button', { name: 'Confirm' }));
  expect(changes).toEqual([{ section: 'clusters', name: 'sales', revision: 2, target: 'pg-1', action: 'promote', confirm: 'sales' }]);
});

it('confirms creation with the selected storage class and image registry', async () => {
  const { user, changes } = setup();
  await user.click(await screen.findByRole('button', { name: 'Stateful' }));
  await user.selectOptions(screen.getByRole('combobox', { name: /Environment/ }), '2');
  await user.selectOptions(screen.getByRole('combobox', { name: /Registry/ }), '12');
  await user.selectOptions(screen.getByRole('combobox', { name: /Driver/ }), 'local');
  await user.type(screen.getByPlaceholderText('index'), 'sales');
  await user.type(screen.getByPlaceholderText('redis:8-alpine'), 'redis:8');
  await user.click(screen.getByRole('button', { name: 'Create and deploy' }));
  expect(changes).toEqual([]);
  await user.click(await screen.findByRole('button', { name: 'Confirm' }));
  expect(changes[0]).toMatchObject({ section: 'stateful', action: 'create', name: 'sales', scope: '2', driver: 'local',
    registry: 12, image: 'redis:8', target: '/data', port: 8080, replicas: 1 });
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
