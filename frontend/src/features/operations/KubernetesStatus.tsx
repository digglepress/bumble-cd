import { useState } from 'react';
import { z } from 'zod';

import { request } from '@/lib/api/client';
import {
  BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDGroup, BumbleCDStack,
  BumbleCDText, BumbleCDTextarea,
} from '@/ui';

const status = z.object({
  metrics: z.record(z.string(), z.union([z.string(), z.number(), z.boolean(), z.null()])),
  pods: z.object({ name: z.string(), phase: z.string(), restarts: z.number() }).array(),
  more: z.boolean(),
  events: z.object({ level: z.string(), time: z.string(), reason: z.string() }).array(),
});
const logs = z.object({ log: z.string() });
const path = 'operations/inspect/';

export function KubernetesStatus({ fleet, service, csrf }: { fleet: number; service: string; csrf: string }) {
  const [details, setDetails] = useState<z.infer<typeof status>>();
  const [selected, setSelected] = useState<{ pod: string; log: string }>();
  const [pending, setPending] = useState('');
  const [error, setError] = useState('');

  async function inspect(pod?: string) {
    setPending(pod ?? 'status');
    setSelected(undefined);
    setError('');
    const body = { report: 'kubernetes', fleet, service, pod };
    try {
      if (pod) {
        const result = await request(path, logs, undefined, { csrf, body });
        setSelected({ pod, log: result.log });
      } else {
        setDetails(undefined);
        setDetails(await request(path, status, undefined, { csrf, body }));
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Workload unavailable.');
    } finally {
      setPending('');
    }
  }

  return <BumbleCDStack gap="xs">
    <BumbleCDGroup>
      <BumbleCDButton variant="default" size="xs" loading={pending === 'status'} disabled={!!pending} onClick={() => void inspect()}>
        {details ? 'Refresh' : 'Inspect'} {service}
      </BumbleCDButton>
      {details && <BumbleCDButton size="xs" variant="default" disabled={!!pending} onClick={() => {
        setDetails(undefined);
        setSelected(undefined);
        setError('');
      }}>Close</BumbleCDButton>}
    </BumbleCDGroup>
    {error && <BumbleCDAlert color="red">{error}</BumbleCDAlert>}
    {details && <>
      <BumbleCDGroup gap="xs">
        {Object.entries(details.metrics).map(([key, value]) =>
          <BumbleCDBadge key={key}>{key.replace(/[A-Z]/g, m => ' ' + m.toLowerCase())} · {String(value ?? '—')}</BumbleCDBadge>)}
      </BumbleCDGroup>
      {!details.pods.length && <BumbleCDText size="sm">No pods reported.</BumbleCDText>}
      {details.pods.map(p => <BumbleCDGroup key={p.name} justify="space-between">
        <BumbleCDText size="sm">{p.name} · {p.phase} · {p.restarts} restarts</BumbleCDText>
        <BumbleCDButton size="xs" variant="default" aria-label={'Logs for ' + p.name}
          loading={pending === p.name} disabled={!!pending} onClick={() => void inspect(p.name)}>Logs</BumbleCDButton>
      </BumbleCDGroup>)}
      {details.more && <BumbleCDText size="xs">Showing the first 100 pods.</BumbleCDText>}
      {selected && <BumbleCDTextarea label={selected.pod} readOnly rows={8} value={selected.log || 'No recent output.'}
        description="Last 100 lines from the main container, up to 32 KB." />}
      {details.events.map((e, i) => <BumbleCDText size="sm" key={i}>{new Date(e.time).toLocaleString()} · {e.level} · {e.reason}</BumbleCDText>)}
    </>}
  </BumbleCDStack>;
}
