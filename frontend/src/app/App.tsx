import { Suspense, useEffect, useState } from 'react';
import { Outlet, ScrollRestoration, useBlocker, useLoaderData, useLocation, useMatches, useRouteLoaderData } from 'react-router-dom';

import type { Bootstrap } from '@/lib/api/contracts';
import { PendingForms } from '@/lib/hooks';
import { documentTitle, screenTitle } from '@/lib/routes';
import { useUiStore } from '@/stores/ui';
import { WaggleTheme } from '@/theme/WaggleTheme';
import { AppFrame, LoadingState, WaggleBox } from '@/ui';

export function App() {
  const [pending] = useState(() => new Set<symbol>());
  useBlocker(({ currentLocation, nextLocation }) =>
    pending.size > 0 && currentLocation.pathname !== nextLocation.pathname &&
    !window.confirm('Discard unsaved changes?'),
  );
  const bootstrap = useLoaderData<Bootstrap>();
  const scheme = useUiStore((state) => state.scheme);
  useEffect(() => {
    document.title = bootstrap.breadcrumbs.length
      ? documentTitle(bootstrap.breadcrumbs)
      : screenTitle(bootstrap.screen) + ' · Waggle';
  }, [bootstrap]);

  return (
    <WaggleTheme scheme={scheme}>
      <PendingForms.Provider value={pending}><Outlet /></PendingForms.Provider>
      <ScrollRestoration />
    </WaggleTheme>
  );
}

export function Workspace() {
  const bootstrap = useRouteLoaderData<Bootstrap>('root')!;
  const { scheme, navigationOpen, toggleNavigation, closeNavigation, toggleScheme } = useUiStore();
  const { pathname } = useLocation();
  const group = useMatches().find((match) => typeof match.handle === 'string')?.handle;
  return (
    <AppFrame
      bootstrap={bootstrap}
      path={typeof group === 'string' ? group : pathname}
      scheme={scheme}
      navigationOpen={navigationOpen}
      onToggleNavigation={toggleNavigation}
      onCloseNavigation={closeNavigation}
      onToggleScheme={toggleScheme}
      breadcrumbs={bootstrap.breadcrumbs}
      tabs={bootstrap.tabs}
      messages={bootstrap.messages}
    >
      <WaggleBox key={pathname}>
        <Suspense fallback={<LoadingState label="Loading page" />}>
          <Outlet />
        </Suspense>
      </WaggleBox>
    </AppFrame>
  );
}
