import '@testing-library/jest-dom/vitest';
import { cleanup, render } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router-dom';
import { afterEach, vi } from 'vitest';

import { routes } from '@/app/router';
import { bootstrapSchema, type Bootstrap } from '@/lib/api/contracts';

window.matchMedia = vi.fn().mockImplementation((media: string) => ({
  matches: false, media, addListener: vi.fn(), removeListener: vi.fn(),
  addEventListener: vi.fn(), removeEventListener: vi.fn(),
}));
window.scrollTo = vi.fn();
Element.prototype.scrollIntoView = vi.fn();
Object.defineProperty(document, 'fonts', { configurable: true, value: Object.assign(new EventTarget(), { ready: Promise.resolve() }) });
globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
};

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  sessionStorage.clear();
  localStorage.clear();
});

export function renderPage(path: string, overrides: Partial<Bootstrap>) {
  const bootstrap = bootstrapSchema.parse({
    id: null, csrf: 'masked-token', username: 'operator', staff: true, superuser: false,
    version: 'dev', login: '/login/', logout: '/logout/', ...overrides,
  });
  const router = createMemoryRouter(routes, {
    initialEntries: [path], hydrationData: { loaderData: { root: bootstrap } },
  });
  render(<RouterProvider router={router} />);
  return router;
}
