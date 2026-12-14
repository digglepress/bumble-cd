// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { z } from 'zod';

import { ApiError, errorDescription, request, useResource } from './client';

const payload = z.object({ id: z.number() });

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it('binds writes to the current Django session and validates the reply', async () => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({ id: 8, extra: true }));
  vi.stubGlobal('fetch', fetcher);
  await expect(request('widgets/', payload, undefined, { csrf: 'masked', body: { name: 'demo' } }))
    .resolves.toEqual({ id: 8 });
  expect(fetcher).toHaveBeenCalledWith('/api/ui/v1/widgets/', expect.objectContaining({
    credentials: 'same-origin', method: 'POST', body: '{"name":"demo"}',
    headers: { 'Content-Type': 'application/json', 'X-CSRFToken': 'masked' },
  }));
});

it.each([
  [400, { errors: { slug: [{ message: 'Invalid slug' }] } }, 'Invalid slug'],
  [409, { error: 'Version conflict' }, 'Version conflict'],
  [422, { detail: 'Wrong input' }, 'Wrong input'],
  [401, {}, 'session'],
  [403, {}, 'access'],
  [404, {}, 'found'],
  [500, null, '500'],
  [200, { id: 'invalid' }, 'could not read'],
] as const)('reports HTTP %i and contract errors', async (status, body, reason) => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(Response.json(body, { status })));
  await expect(request('widgets/', payload)).rejects.toMatchObject({ status, message: expect.stringContaining(reason) });
});

it('distinguishes network failures from cancelled requests', async () => {
  const fail = new TypeError('disconnected');
  vi.stubGlobal('fetch', vi.fn().mockRejectedValue(fail));
  await expect(request('widgets/', payload)).rejects.toMatchObject({ status: 0 });
  await expect(request('widgets/', payload, AbortSignal.abort())).rejects.toBe(fail);
});

it('discards late responses after switching resources and retains the last good result during a refresh failure', async () => {
  let resolveLate!: (value: Response) => void;
  const late = new Promise<Response>((resolve) => { resolveLate = resolve; });
  const fetcher = vi.fn().mockReturnValueOnce(late)
    .mockResolvedValueOnce(Response.json({ id: 2 }))
    .mockResolvedValueOnce(new Response('unavailable', { status: 503 }));
  vi.stubGlobal('fetch', fetcher);
  const { result, rerender } = renderHook((path: string) => useResource(path, payload), { initialProps: 'one/' });
  rerender('two/');
  await waitFor(() => expect(result.current.data?.id).toBe(2));
  expect(fetcher.mock.calls[0]![1].signal.aborted).toBe(true);
  await act(async () => { resolveLate(Response.json({ id: 1 })); });
  expect(result.current.data?.id).toBe(2);
  act(() => result.current.reload());
  await waitFor(() => expect(result.current.error?.status).toBe(503));
  expect(result.current.data?.id).toBe(2);
  expect(result.current.refreshing).toBe(false);
});

it.each([[401, 'session'], [403, 'permission'], [404, 'deleted'], [500, 'message']] as const)(
  'explains %i in the UI', (status, text) => {
    expect(errorDescription(new ApiError('message', status))).toContain(text);
    expect(errorDescription(undefined)).toBeUndefined();
  },
);
