// @vitest-environment jsdom
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

const panel = {
  title: 'Control plane', links: [], rows: [],
  sections: [{
    fields: [{
      name: 'domain', label: 'Dashboard hostname', kind: 'text', value: 'example.org', choices: [],
      disabled: false, required: true, help: '', errors: [],
    }],
    errors: [], fixed: { action: 'settings' }, submit: 'Save control-plane settings',
  }],
  upgrade: {
    heading: 'Installed version v1.0.40', message: '', warning: 'Could not verify the latest GitHub release.',
    busy: false, can_check: true,
  },
  action: null,
};
const available = {
  ...panel,
  upgrade: { ...panel.upgrade, warning: '', message: 'BumbleCD v1.0.41 is available.' },
  action: { label: 'Upgrade to v1.0.41', fields: { version: 'v1.0.41' } },
};

function openControlPlane(response: unknown) {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValueOnce(Response.json(response)));
  renderPage('/upgrade/', { screen: 'panel', panelPath: 'panels/upgrade/' });
  return userEvent.setup();
}

it('keeps Upgrade visible with a reason and preserves settings when checking for updates', async () => {
  const user = openControlPlane(panel);
  const upgrade = await screen.findByRole('button', { name: 'Upgrade' });
  expect(upgrade).toBeVisible();
  expect(upgrade).toBeDisabled();
  expect(upgrade).toHaveAccessibleDescription(panel.upgrade.warning);
  const domain = screen.getByRole('textbox', { name: /Dashboard hostname/ });
  await user.clear(domain);
  await user.type(domain, 'edited.example.org');
  vi.mocked(fetch).mockResolvedValueOnce(Response.json(available));
  await user.click(screen.getByRole('button', { name: 'Check for updates' }));
  expect(await screen.findByRole('button', { name: available.action.label })).toBeEnabled();
  expect(fetch).toHaveBeenLastCalledWith('/api/ui/v1/panels/upgrade/?refresh=1', expect.anything());
  expect(screen.getByRole('textbox', { name: /Dashboard hostname/ })).toHaveValue('edited.example.org');
});

it('requires confirmation before queuing the displayed upgrade and shows its pending state', async () => {
  const user = openControlPlane(available);
  const upgrade = await screen.findByRole('button', { name: available.action.label });
  await user.click(upgrade);
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' }));
  expect(fetch).toHaveBeenCalledTimes(1);
  await user.click(upgrade);
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({
    ...panel, upgrade: { ...panel.upgrade, busy: true, warning: '', message: 'A control-plane change is queued.' },
  }));
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: available.action.label }));
  expect(fetch).toHaveBeenLastCalledWith('/api/ui/v1/panels/upgrade/', expect.objectContaining({
    method: 'POST', body: JSON.stringify(available.action.fields),
    headers: expect.objectContaining({ 'X-CSRFToken': 'masked-token' }),
  }));
  expect(await screen.findByRole('button', { name: 'Refresh status' })).toBeEnabled();
  expect(screen.getByRole('button', { name: 'Upgrade' })).toBeDisabled();
});

it('disables the old upgrade action when a status refresh fails', async () => {
  const user = openControlPlane(available);
  vi.mocked(fetch).mockResolvedValueOnce(new Response(null, { status: 503 }));
  await user.click(await screen.findByRole('button', { name: 'Check for updates' }));
  expect(await screen.findByRole('button', { name: 'Upgrade' })).toBeDisabled();
  expect(screen.getByText(/Could not refresh/)).toBeVisible();
});

it('keeps a paused upgrade locked until the host permits retry', async () => {
  const message = 'Upgrade paused. Waiting for stable resources and healthy services.';
  const user = openControlPlane({
    ...panel, upgrade: { ...panel.upgrade, busy: true, warning: '', message },
  });
  expect(await screen.findByText(message)).toBeVisible();
  expect(screen.getByRole('button', { name: 'Upgrade' })).toBeDisabled();
  const warning = 'Upgrade deferred before replacement.';
  vi.mocked(fetch).mockResolvedValueOnce(Response.json({
    ...available, upgrade: { ...available.upgrade, warning },
  }));
  await user.click(screen.getByRole('button', { name: 'Refresh status' }));
  expect(await screen.findByText(warning)).toBeVisible();
  expect(screen.getByRole('button', { name: available.action.label })).toBeEnabled();
});
