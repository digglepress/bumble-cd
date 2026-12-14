import { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { useBeforeUnload, useSearchParams } from 'react-router-dom';

export const PendingForms = createContext<Set<symbol> | null>(null);

export function useUrlFilter(key: string, fallback = '') {
  const [params, setParams] = useSearchParams();
  const setValue = (value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true, preventScrollReset: true });
  };
  return [params.get(key) ?? fallback, setValue] as const;
}

/** One router blocker handles every form on the page. */
export function useUnsavedChanges(dirty: boolean) {
  const pending = useContext(PendingForms);
  useEffect(() => {
    if (!dirty || !pending) return;
    const id = Symbol();
    pending.add(id);
    return () => { pending.delete(id); };
  }, [pending, dirty]);

  useBeforeUnload(useCallback((event) => {
    if (dirty) {
      event.preventDefault();
      event.returnValue = '';
    }
  }, [dirty]));
}

/** Preserve a form draft for the current browser session. */
export function useDraft(key: string, initial = '') {
  const [value, setValue] = useState(() => {
    try {
      return sessionStorage.getItem(key) ?? initial;
    } catch {
      return initial;
    }
  });

  useEffect(() => {
    try {
      if (value) sessionStorage.setItem(key, value);
      else sessionStorage.removeItem(key);
    } catch {
      /* Drafts are best effort. */
    }
  }, [key, value]);

  const clear = useCallback(() => {
    try {
      sessionStorage.removeItem(key);
    } catch {
      /* ignore */
    }
  }, [key]);

  return [value, setValue, clear] as const;
}

/** Subscribe to a CSS media query using window.matchMedia. */
export function useMediaQuery(query: string): boolean {
  const [matches, setMatches] = useState(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return false;
    return window.matchMedia(query).matches;
  });

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const media = window.matchMedia(query);
    setMatches(media.matches);
    const update = (event: MediaQueryListEvent) => setMatches(event.matches);
    media.addEventListener('change', update);
    return () => media.removeEventListener('change', update);
  }, [query]);

  return matches;
}
