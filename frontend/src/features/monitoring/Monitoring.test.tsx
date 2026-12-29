// @vitest-environment jsdom
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

function loadScaling(overrides = {}) {
  const data = {
    can_manage: true, policy: {}, revision: 9, replicas: 2, cpu_limit: 500, memory_limit: 128,
    current: null, name: 'api', blocked: '', status: '', events: [], ...overrides,
  };
  const fetcher = vi.fn(async (_url: string, init: RequestInit) => Response.json(
    init.method === 'POST' ? { message: 'Scaling saved.' } : data,
  ));
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/scaling/', { screen: 'scaling', id: 4 });
  return fetcher;
}

it('submits only the manual replica count and current policy revision', async () => {
  const user = userEvent.setup();
  const fetcher = loadScaling();
  await user.click(await screen.findByRole('button', { name: 'Save scaling policy' }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/ui/v1/services/4/scaling/', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ automatic: false, revision: 9, replicas: 2 }),
  })));
});

it('requires a deployed limit for a resource target', async () => {
  const user = userEvent.setup();
  loadScaling({ cpu_limit: null });
  await user.selectOptions(await screen.findByRole('combobox', { name: /Mode/ }), 'automatic');
  expect(screen.getByLabelText(/CPU target/)).toBeDisabled();
  expect(screen.getByLabelText(/Memory target/)).toBeEnabled();
});

it('rejects inconsistent replica bounds before submitting', async () => {
  const user = userEvent.setup();
  const fetcher = loadScaling();
  await user.selectOptions(await screen.findByRole('combobox', { name: /Mode/ }), 'automatic');
  const field = screen.getByRole('textbox', { name: /Minimum replicas/ });
  await user.clear(field);
  await user.type(field, '8');
  await user.click(screen.getByRole('button', { name: 'Save scaling policy' }));
  expect(await screen.findByText(/Minimum replicas cannot exceed/)).toBeVisible();
  expect(fetcher).toHaveBeenCalledTimes(1);
});

it('allows zero with a queue and a scheduled minimum, with no local targets', async () => {
  const user = userEvent.setup();
  const fetcher = loadScaling({ cpu_limit: null, memory_limit: null });
  await user.selectOptions(await screen.findByRole('combobox', { name: /Mode/ }), 'automatic');
  await user.click(screen.getByRole('button', { name: 'Decrease Minimum replicas' }));
  await user.selectOptions(screen.getByLabelText(/Event metric/), 'redis');
  await user.type(screen.getByLabelText(/Daily window/), '22:00-07:00');
  await user.click(screen.getByRole('button', { name: 'Increase Scheduled minimum' }));
  await user.click(screen.getByRole('button', { name: 'Save scaling policy' }));
  await waitFor(() => expect(fetcher.mock.calls.some(([, init]) => init.method === 'POST')).toBe(true));
  const body = fetcher.mock.calls.find(([, init]) => init.method === 'POST')?.[1].body;
  expect(JSON.parse(String(body))).toMatchObject({ minimum: 0, metric: 'redis', scheduled: 2, schedule: '22:00-07:00' });
});

it('withholds scaling controls from read-only members', async () => {
  loadScaling({ can_manage: false });
  expect(await screen.findByText(/Ask an owner/)).toBeVisible();
  expect(screen.queryByRole('button', { name: 'Save scaling policy' })).toBeNull();
});

it('marks stale monitoring readings as historical', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({
    stale: true, events: [], history: [{ at: new Date().toISOString(), cpu: 28 }], nodes: [],
  })));
  renderPage('/monitoring/', { screen: 'monitoring', canMonitor: true });
  expect(await screen.findByText(/historical readings/)).toBeVisible();
  expect(within(screen.getByRole('region', { name: 'Operational summary' })).getByText('28%')).toBeVisible();
});

it('shows the empty service history without reporting zero usage', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => Response.json({ stale: true, events: [], history: [], replicas: [] })));
  renderPage('/apps/4/monitoring/', { screen: 'monitoring', id: 4 });
  expect(await screen.findByText('No readings yet')).toBeVisible();
  expect(screen.queryByText('0 MiB')).toBeNull();
});
