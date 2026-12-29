import { useState } from 'react';
import { z } from 'zod';

import { request } from '@/lib/api/client';
import {
  BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDCard, BumbleCDGroup, BumbleCDNativeSelect,
  BumbleCDStack, BumbleCDText, ConfirmDialog, FormFieldGrid, Section,
} from '@/ui';

const report = z.object({
  services: z.object({
    id: z.number(), project: z.string(), environment: z.string(), slug: z.string(), image: z.string(),
    replicas: z.number(), latest: z.number().nullable(), state: z.string(), review: z.string().optional(),
  }).array().optional(),
  after: z.number().nullish(),
});

export function RemotePanel({ targets, csrf }: { targets: string[]; csrf: string }) {
  const [filters, setFilters] = useState<Record<string, unknown>>({});
  const [pending, setPending] = useState(false);
  const [result, setResult] = useState<z.infer<typeof report>>();
  const [notice, setNotice] = useState({ message: '', error: false });
  const [approval, setApproval] = useState<{ body: Record<string, unknown>; confirm: string }>();
  const busy = !!approval;
  function send(body: Record<string, unknown>, confirm: string) {
    setApproval({ body, confirm });
  }
  async function inspect(body: Record<string, unknown>) {
    setPending(true);
    setNotice({ message: '', error: false });
    setResult(undefined);
    try {
      if (body.action === 'deploy') {
        const reply = await request('cluster/peers/', z.object({ message: z.string() }), undefined, { body, csrf });
        setNotice({ message: reply.message, error: false });
      } else {
        setFilters(body);
        setResult(await request('cluster/peers/', report, undefined, { body, csrf }));
      }
    } catch (error) {
      setNotice({ message: error instanceof Error ? error.message : 'Remote request failed.', error: true });
    } finally {
      setPending(false);
      setApproval(undefined);
    }
  }
  return <>
    {notice.message && <BumbleCDAlert color={notice.error ? 'red' : 'green'}>{notice.message}</BumbleCDAlert>}
    <Section title="Remote Swarms" hint="Select a connected BumbleCD installation to inspect its services and latest deployments.">
      <BumbleCDCard><form onSubmit={e => {
        e.preventDefault();
        void inspect({ action: 'inspect', target: new FormData(e.currentTarget).get('target') });
      }}>
        <BumbleCDStack>
          <FormFieldGrid>
            <BumbleCDNativeSelect name="target" label="Cluster" description="Uses the token mounted on this control plane."
              data={targets} required disabled={pending || busy} onChange={() => setResult(undefined)} />
          </FormFieldGrid>
          <BumbleCDGroup><BumbleCDButton type="submit" loading={pending} disabled={busy || !targets.length}>Inspect cluster</BumbleCDButton></BumbleCDGroup>
        </BumbleCDStack>
      </form></BumbleCDCard>
      {result?.services?.length === 0 && <BumbleCDText>No services visible to this connection.</BumbleCDText>}
      {result?.services?.map(row => <BumbleCDCard key={row.id}>
        <BumbleCDGroup justify="space-between">
          <BumbleCDStack gap="xs">
            <BumbleCDText fw={600}>{row.project} / {row.environment} / {row.slug}</BumbleCDText>
            <BumbleCDText size="sm">{row.image || 'Git build'} · {row.replicas} configured replicas</BumbleCDText>
          </BumbleCDStack>
          <BumbleCDGroup>
            <BumbleCDBadge>{row.latest && '#' + row.latest + ' · '}{row.state}</BumbleCDBadge>
            {row.review && <BumbleCDButton variant="default" disabled={busy || pending}
              onClick={() => send({ action: 'deploy', review: row.review },
                'Deploy the current configuration of ' + row.slug + ' in ' + row.environment + ' on ' + filters.target + '?')}>
              Deploy
            </BumbleCDButton>}
          </BumbleCDGroup>
        </BumbleCDGroup>
      </BumbleCDCard>)}
      {result?.after && <BumbleCDButton variant="default" disabled={pending || busy} onClick={() => void inspect({ ...filters, after: result.after })}>Next services</BumbleCDButton>}
    </Section>
    {approval && <ConfirmDialog opened title="Confirm operation" description={approval.confirm} confirmLabel="Confirm"
      busy={pending} onClose={() => setApproval(undefined)} onConfirm={() => void inspect(approval.body)} />}
  </>;
}
