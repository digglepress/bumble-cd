// @vitest-environment jsdom
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';

import { renderPage } from '@/test/render';

const job = { id: 7, name: 'report', command: 'echo hello', schedule: '* * * * *', timeout: 60, revision: 2, enabled: true };
const run = {
  id: 31, job_id: 7, deployment_id: 42, name: 'report', state: 'succeeded', exit_code: 0, actor__username: 'admin',
  created_at: new Date().toISOString(), scheduled_for: null, message: '', cancel_requested: false, finished_at: new Date().toISOString(),
};

function load(overrides = {}, conflict = false) {
  const data = { jobs: [job], runs: [], name: 'api', deployment: 42, blocked: '', ...overrides };
  const fetcher = vi.fn(async (url: string, options: RequestInit) => {
    if (options.method === 'POST') return conflict
      ? Response.json({ detail: 'This job has changed.' }, { status: 409 })
      : Response.json({ message: 'Saved.' });
    return Response.json(url.endsWith('31/') ? { command: job.command, output: 'report ready' } : data);
  });
  vi.stubGlobal('fetch', fetcher);
  renderPage('/apps/4/jobs/', { screen: 'jobs', id: 4 });
  return fetcher;
}

it('creates a manual job with an empty schedule', async () => {
  const user = userEvent.setup();
  const fetcher = load({ jobs: [] });
  await user.click(await screen.findByRole('button', { name: 'New job' }));
  await user.type(screen.getByRole('textbox', { name: /Job name/ }), 'test-job');
  await user.type(screen.getByRole('textbox', { name: /Command/ }), 'pwd');
  await user.click(screen.getByRole('button', { name: 'Save job' }));
  await screen.findByText('Saved.');
  const post = fetcher.mock.calls.find(([, options]) => options.method === 'POST');
  expect(JSON.parse(String(post?.[1].body))).toMatchObject({ action: 'create', name: 'test-job', command: 'pwd', schedule: '', timeout: 600 });
});

it('validates a partial cron schedule before sending it', async () => {
  const user = userEvent.setup();
  const fetcher = load();
  await user.click(await screen.findByRole('button', { name: 'Edit' }));
  await user.clear(screen.getByLabelText('Schedule (UTC)'));
  await user.type(screen.getByLabelText('Schedule (UTC)'), '0 7 *');
  await user.click(screen.getByRole('button', { name: 'Save job' }));
  expect(await screen.findByText(/Enter five cron fields/)).toBeVisible();
  expect(fetcher.mock.calls.some(([, options]) => options.method === 'POST')).toBe(false);
});

it('keeps edits visible when the definition changed elsewhere', async () => {
  const user = userEvent.setup();
  load({}, true);
  await user.click(await screen.findByRole('button', { name: 'Edit' }));
  const command = screen.getByRole('textbox', { name: /Command/ });
  await user.type(command, ' world');
  await user.click(screen.getByRole('button', { name: 'Save job' }));
  expect(await screen.findByText('This job has changed.')).toBeVisible();
  expect(command).toHaveValue('echo hello world');
});

it.each([['Pause', 'pause'], ['Run now', 'run'], ['Resume', 'resume']])('submits the job revision for %s', async (button, action) => {
  const user = userEvent.setup();
  const fetcher = load({ jobs: [{ ...job, enabled: action !== 'resume' }] });
  await user.click(await screen.findByRole('button', { name: button }));
  await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/ui/v1/services/4/jobs/', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ action, id: 7, revision: 2 }),
  })));
});

it('requires confirmation before deleting a definition', async () => {
  const user = userEvent.setup();
  const fetcher = load();
  await user.click(await screen.findByRole('button', { name: 'Delete' }));
  const modal = within(await screen.findByRole('dialog'));
  expect(fetcher.mock.calls.some(([, options]) => options.method === 'POST')).toBe(false);
  await user.click(modal.getByRole('button', { name: 'Delete job' }));
  await screen.findByText('Saved.');
  expect(fetcher).toHaveBeenCalledWith('/api/ui/v1/services/4/jobs/', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ action: 'delete', id: 7, revision: 2 }),
  }));
});

it('prevents overlapping runs and can cancel by run id', async () => {
  const user = userEvent.setup();
  const fetcher = load({ runs: [{ ...run, finished_at: null, state: 'running', exit_code: null }] });
  expect(await screen.findByRole('button', { name: 'Run now' })).toBeDisabled();
  await user.click(screen.getByRole('button', { name: 'Cancel run' }));
  await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Cancel run' }));
  await screen.findByText('Saved.');
  expect(fetcher).toHaveBeenCalledWith('/api/ui/v1/services/4/jobs/', expect.objectContaining({
    method: 'POST', body: JSON.stringify({ action: 'cancel', id: 31 }),
  }));
});

it('fetches command output only when expanded', async () => {
  const user = userEvent.setup();
  const fetcher = load({ runs: [run] });
  const show = await screen.findByRole('button', { name: 'View output' });
  expect(fetcher.mock.calls.some(([url]) => url.endsWith('/31/'))).toBe(false);
  await user.click(show);
  expect(await screen.findByText(/report ready/)).toBeVisible();
  await user.click(screen.getByRole('button', { name: 'Hide output' }));
  expect(screen.queryByText(/report ready/)).toBeNull();
});
