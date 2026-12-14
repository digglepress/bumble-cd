// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import { useGitSource } from './GitSourceSelect';

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const repo = { name: 'org/app', url: 'https://github.com/org/app.git', default_branch: 'stable' };

it('fetches branches across pages and selects the provider default only when it exists', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ items: [repo], next: '' }))
    .mockResolvedValueOnce(Response.json({ items: ['main'], next: 'after' }))
    .mockResolvedValueOnce(Response.json({ items: ['stable', 'main'], next: '' }));
  vi.stubGlobal('fetch', fetcher);
  const { result, rerender } = renderHook((name: string) => useGitSource('2', name), { initialProps: '' });
  await waitFor(() => expect(result.current.repositories?.options.size).toBe(1));
  expect(fetcher).toHaveBeenCalledTimes(1);
  rerender(repo.url);
  await waitFor(() => expect(result.current.defaultBranch).toBe('stable'));
  expect([...result.current.branches!.options.keys()]).toEqual(['main', 'stable']);
  const request = new URL(fetcher.mock.calls[2]![0]);
  expect(request.searchParams.get('cursor')).toBe('after');
  expect(request.searchParams.get('repository')).toBe(repo.url);
});

it('aborts in-flight requests on connection change and ignores late data', async () => {
  let resolve!: (value: Response) => void;
  const old = new Promise<Response>(done => { resolve = done; });
  const fetcher = vi.fn().mockReturnValueOnce(old).mockResolvedValueOnce(Response.json({ items: [], next: '' }));
  vi.stubGlobal('fetch', fetcher);
  const { result, rerender } = renderHook((id: string) => useGitSource(id, ''), { initialProps: '1' });
  rerender('2');
  expect(fetcher.mock.calls[0]![1].signal.aborted).toBe(true);
  await waitFor(() => expect(result.current.repositories?.loading).toBeFalsy());
  await act(async () => { resolve(Response.json({ items: [repo], next: '' })); });
  expect(result.current.repositories?.options.size).toBe(0);
  rerender('');
  expect(result.current.repositories).toBeUndefined();
});

it('stops when the branch provider repeats a cursor', async () => {
  const fetcher = vi.fn()
    .mockResolvedValueOnce(Response.json({ items: [repo], next: '' }))
    .mockImplementation(async () => Response.json({ items: ['main'], next: 'repeat' }));
  vi.stubGlobal('fetch', fetcher);
  const { result } = renderHook(() => useGitSource('2', repo.url));
  await waitFor(() => expect(result.current.branches?.failed).toBe(true));
  expect(fetcher).toHaveBeenCalledTimes(3);
  expect(result.current.defaultBranch).toBe('');
});
