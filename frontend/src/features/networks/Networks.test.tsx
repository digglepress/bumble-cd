// @vitest-environment jsdom
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { renderPage } from '@/test/render';
import { sources } from './Networks';
import { readHeaders } from './Traffic';

const net = { id: 7, name: 'Prohub / Staging', owner: 2, description: '', driver: 'overlay',
  docker_name: 'env-2', docker_id: 'abc', encrypted: false, attachable: true, subnet: '', gateway: null,
  environments: [1], direct: [4], services: [], used: true };

it('distinguishes the protected network, inheritance and direct access', () => {
  expect(sources(net, 2).label).toBe('Default');
  expect(sources(net, 1, 3).label).toBe('Inherited');
  expect(sources(net, 1, 4).label).toBe('Inherited + direct');
  expect(sources({ ...net, environments: [] }, 1, 4).label).toBe('Direct');
});

it('preserves header values with colons and rejects ambiguous entries', () => {
  expect(readHeaders('X-Link: https://example.org\nX-Remove:')).toEqual({
    'X-Link': 'https://example.org', 'X-Remove': '',
  });
  expect(() => readHeaders('X-Test')).toThrow();
  expect(() => readHeaders('X-Test: 1\nX-Test: 2')).toThrow();
});

it('saves private traffic independently and hides unauthorized gateway controls', async () => {
  const user = userEvent.setup();
  const payload = { revision: 0, enabled: [], sections: ['private'], peers: [], status: 'Disabled', private: {} };
  const fetcher = vi.fn(async (path: string, options: RequestInit) => Response.json(
    options.method === 'POST' ? { ...payload, revision: 1 } : path.endsWith('/traffic/') ? payload
      : { networks: [], services: [], environment: 1, private: true, traffic: true }
  ));
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/networks/', { screen: 'serviceNetworks', id: 4, networkPermissions: ['view', 'balance'] });
  await user.click(await screen.findByRole('button', { name: 'Private routing and API gateway' }, { timeout: 4000 }));
  await user.type(await screen.findByLabelText(/Private DNS alias/), 'api.internal');
  await user.click(screen.getByLabelText('Internal TLS'));
  expect(screen.queryByRole('button', { name: 'API gateway' })).not.toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Save load balancer' }));
  const post = fetcher.mock.calls.find(([, o]) => o.method === 'POST');
  expect(post?.[0]).toBe('/api/ui/v1/services/4/traffic/');
  expect(JSON.parse(String(post?.[1].body))).toMatchObject({
    section: 'private', revision: 0, settings: { alias: 'api.internal', tls: true },
  });
});

it('requires confirmation before removing only the direct link', async () => {
  const user = userEvent.setup();
  const fetcher = vi.fn(async (_path: string, options: RequestInit) => Response.json(
    options.method === 'POST' ? { ok: true } : { networks: [net], services: [], environment: 1, private: true }
  ));
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/networks/', { screen: 'serviceNetworks', id: 4, networkPermissions: ['view', 'detach_service'] });
  await user.click(await screen.findByText(net.name, {}, { timeout: 4000 }));
  await user.click(await screen.findByRole('button', { name: 'Detach network' }));
  expect(fetcher.mock.calls.filter(([, o]) => o.method === 'POST')).toHaveLength(0);
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Detach network' }));
  const post = fetcher.mock.calls.find(([, o]) => o.method === 'POST');
  expect(post?.[0]).toBe('/api/ui/v1/services/4/networks/');
  expect(JSON.parse(String(post?.[1].body))).toEqual({ action: 'detach', network: 7, confirm: true });
});
