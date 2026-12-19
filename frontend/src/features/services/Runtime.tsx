import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { z } from 'zod';

import { request } from '@/lib/api/client';
import {
  Section, StatusBadge, WaggleAlert, WaggleButton, WaggleCard, WaggleGroup,
  WaggleNativeSelect, WaggleStack, WaggleText,
} from '@/ui';

const policy = z.enum(['automatic', 'monitor', 'paused']);
export const runtimeSchema = z.object({
  policy, state: z.string(), message: z.string(), checked_at: z.string().nullable(),
  applied_id: z.number().nullable(), can_manage: z.boolean(),
  replicas: z.array(z.object({ task: z.string(), checks: z.record(z.string(), z.string()) })),
});
export const eventsSchema = z.array(z.object({
  id: z.number(), created_at: z.string(), level: z.string(), code: z.string(), message: z.string(),
  application_id: z.number().nullable(), application__slug: z.string().nullable(),
}));

const policies = [
  { value: 'automatic', label: 'Automatic' }, { value: 'monitor', label: 'Monitor only' }, { value: 'paused', label: 'Paused' },
];
const descriptions = {
  automatic: 'Repair drift from the last successful deployment and replace replicas that fail startup or liveness checks.',
  monitor: 'Record changes and probe failures without repairing the service.',
  paused: 'Pause recovery and drift monitoring. Configured traffic checks continue.',
};

export function useRuntimeRefresh(enabled: boolean, reload: () => void) {
  useEffect(() => {
    if (!enabled) return;
    const timer = window.setInterval(() => { if (!document.hidden) reload(); }, 15000);
    return () => window.clearInterval(timer);
  }, [enabled, reload]);
}

export function Recovery({ runtime, path, csrf, reload }: {
  runtime: z.infer<typeof runtimeSchema>, path: string, csrf: string, reload: () => void,
}) {
  const [draft, setDraft] = useState<z.infer<typeof policy>>();
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const selected = draft ?? runtime.policy;
  async function save() {
    setSaving(true);
    setError('');
    try {
      await request(path + 'reconciliation/', z.object({ message: z.string() }), undefined, { csrf, body: { policy: selected } });
      setDraft(undefined);
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the policy.');
    } finally { setSaving(false); }
  }

  return (
    <WaggleCard>
      <WaggleStack gap="sm">
        <WaggleGroup justify="space-between">
          <WaggleText fw={600}>Service recovery</WaggleText>
          <StatusBadge state={runtime.state} tone={
            ['blocked', 'capacity', 'missing'].includes(runtime.state) ? 'danger' :
              ['revision', 'drift', 'unready', 'maintenance', 'unknown'].includes(runtime.state) ? 'warning' :
                runtime.state === 'repairing' ? 'info' : undefined
          } />
        </WaggleGroup>
        <WaggleText size="sm">{runtime.message || (runtime.state === 'paused' ? 'Automatic recovery is paused.'
          : runtime.state === 'stopped' ? 'Stopped by an operator.'
            : runtime.applied_id ? 'Awaiting the next check.' : 'No active deployment to check.')}</WaggleText>
        <WaggleGroup gap="xs">
          {runtime.applied_id && <WaggleText size="xs">Applied deployment #{runtime.applied_id}</WaggleText>}
          {runtime.checked_at && <WaggleText size="xs">Checked {new Date(runtime.checked_at).toLocaleString()}</WaggleText>}
        </WaggleGroup>
        {runtime.replicas.map(({ task, checks }) => (
          <WaggleGroup key={task} gap="xs">
            <code>{task}</code>
            {Object.entries(checks).map(([kind, status]) =>
              <StatusBadge key={kind} state={status} tone={status === 'passed' ? 'success' : status === 'failed' ? 'danger' : 'warning'}
                label={kind + ' · ' + status} />)}
          </WaggleGroup>
        ))}
        <WaggleGroup align="end">
          <WaggleNativeSelect flex={1} label="Recovery policy" data={policies} value={selected}
            disabled={!runtime.can_manage || saving} onChange={event => setDraft(policy.parse(event.currentTarget.value))} />
          {runtime.can_manage && (
            <WaggleButton loading={saving} onClick={() => void save()}
              disabled={selected === runtime.policy && runtime.state !== 'blocked'}>
              {selected === runtime.policy && runtime.state === 'blocked' ? 'Retry recovery' : 'Save policy'}
            </WaggleButton>
          )}
        </WaggleGroup>
        <WaggleText size="xs">{descriptions[selected]}</WaggleText>
        {error && <WaggleAlert color="red">{error}</WaggleAlert>}
      </WaggleStack>
    </WaggleCard>
  );
}

export function Events({ events, cluster = false, title }: { events: z.infer<typeof eventsSchema>, cluster?: boolean, title?: string }) {
  const [filter, setFilter] = useState('');
  const [count, setCount] = useState(5);
  const items = events.filter(event => !filter || event.level === filter);
  return (
    <Section title={title ?? (cluster ? 'Cluster events' : 'Service events')} hint="Most recent first · retained for 14 days">
      <WaggleCard>
        <WaggleStack gap="md">
          <WaggleNativeSelect aria-label="Filter events" value={filter} maw={240}
            data={[{ value: '', label: 'All events' }, { value: 'warning', label: 'Warnings' }, { value: 'error', label: 'Errors' }]}
            onChange={event => { setFilter(event.currentTarget.value); setCount(5); }} />
          {!items.length && <WaggleText size="sm">No matching events.</WaggleText>}
          {items.slice(0, count).map(event => (
            <WaggleStack key={event.id} gap={4}>
              <WaggleGroup gap="xs">
                <StatusBadge state={event.level} label={event.code}
                  tone={event.level === 'error' ? 'danger' : event.level === 'warning' ? 'warning' : 'info'} />
                {cluster && event.application_id && <Link to={'/apps/' + event.application_id + '/'}>{event.application__slug}</Link>}
                <WaggleText size="xs">{new Date(event.created_at).toLocaleString()}</WaggleText>
              </WaggleGroup>
              <WaggleText size="sm">{event.message}</WaggleText>
            </WaggleStack>
          ))}
          {items.length > count && <WaggleButton variant="default" onClick={() => setCount(count + 10)}>Show more events</WaggleButton>}
        </WaggleStack>
      </WaggleCard>
    </Section>
  );
}
