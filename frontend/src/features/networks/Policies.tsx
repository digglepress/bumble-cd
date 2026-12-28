import { useState } from 'react';
import { Network } from 'lucide-react';
import { Link } from 'react-router-dom';
import styles from './Networks.module.css';
import { z } from 'zod';
import { request, useResource } from '@/lib/api/client';
import {
  BumbleCDAccordion, BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDGroup,
  BumbleCDMultiSelect, BumbleCDNativeSelect, BumbleCDNumberInput, BumbleCDPaper,
  BumbleCDSelect, BumbleCDSimpleGrid, BumbleCDStack, BumbleCDText, BumbleCDTextInput,
  ErrorState, LoadingState,
} from '@/ui';
import type { Overlay } from './NetworkPicker';

const rule = z.object({ peer: z.string(), action: z.enum(['allow', 'deny']), port: z.number() });
const group = z.object({
  name: z.string(), direction: z.enum(['in', 'out']), targets: z.array(z.string()), rules: rule.array(),
});
const schema = z.object({
  revision: z.number(), groups: group.array(), selectors: z.record(z.string(), z.string()),
  nodes: z.array(z.object({ name: z.string(), state: z.string() })),
});
type Document = z.infer<typeof schema>;
type Group = z.infer<typeof group>;
const path = 'networks/policies/';
const newRule = (): z.infer<typeof rule> => ({ peer: '', action: 'deny', port: 0 });
const cols = { base: 1, sm: 2, lg: 3 };

function PolicyEditor({ data, csrf, reload }: { data: Document; csrf: string; reload: () => void }) {
  const [groups, setGroups] = useState(data.groups);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const choices = Object.entries(data.selectors).map(([value, label]) => ({ value, label }));
  const update = (i: number, patch: Partial<Group>) =>
    setGroups(groups.map((g, j) => j === i ? { ...g, ...patch } : g));
  const covered = data.nodes.length > 0 && data.nodes.every(n => n.state === 'applied');

  async function save() {
    setBusy(true);
    setError('');
    try {
      await request(path, schema, undefined, { csrf, body: { revision: data.revision, groups } });
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to save policies.');
    } finally {
      setBusy(false);
    }
  }

  return <form onSubmit={event => { event.preventDefault(); void save(); }}>
    <BumbleCDStack>
      <BumbleCDGroup justify="space-between">
        <BumbleCDText fw={600}>Agent coverage · Revision {data.revision}</BumbleCDText>
        <BumbleCDButton variant="default" onClick={reload}>Refresh coverage</BumbleCDButton>
      </BumbleCDGroup>
      {!covered && <BumbleCDAlert color="yellow">
        {data.nodes.length ? 'Some nodes have not confirmed this revision.' : 'No Swarm nodes reported.'}
        {' '}Install and run the firewall agent on each Linux node. Traffic can pass until rules are applied.
      </BumbleCDAlert>}
      <BumbleCDGroup>{data.nodes.map(n => <BumbleCDGroup key={n.name} gap="xs">
        <BumbleCDText size="sm">{n.name}</BumbleCDText>
        <BumbleCDBadge variant="dot" color={n.state === 'applied' ? 'green' : 'orange'}>{n.state.charAt(0).toUpperCase() + n.state.slice(1)}</BumbleCDBadge>
      </BumbleCDGroup>)}</BumbleCDGroup>
      <BumbleCDText size="sm">An allow rule limits that direction to the listed peers and ports. Both directions must allow the connection. Deny wins.</BumbleCDText>
      {groups.map((g, i) => <BumbleCDPaper key={i} withBorder p="md">
        <BumbleCDStack>
          <BumbleCDSimpleGrid cols={cols}>
            <BumbleCDTextInput label="Group name" required placeholder="Database access" value={g.name}
              onChange={e => update(i, { name: e.currentTarget.value })} />
            <BumbleCDNativeSelect label="Direction" value={g.direction}
              data={[{ value: 'in', label: 'Inbound' }, { value: 'out', label: 'Outbound' }]}
              onChange={e => update(i, { direction: e.currentTarget.value as Group['direction'] })} />
            <BumbleCDMultiSelect className={styles.targets} label="Apply to" withAsterisk placeholder={g.targets.length ? undefined : 'Select services or environments'}
              data={choices} value={g.targets} searchable={choices.length > 15} onChange={targets => update(i, { targets })} />
          </BumbleCDSimpleGrid>
          {g.rules.map((r, j) => {
            const edit = (patch: Partial<typeof r>) => update(i, { rules: g.rules.map((v, k) => j === k ? { ...v, ...patch } : v) });
            return <BumbleCDStack key={j} gap="xs">
              <BumbleCDSimpleGrid cols={cols}>
                <BumbleCDSelect label={g.direction === 'in' ? 'Source' : 'Destination'} data={choices}
                  placeholder="Select a peer" searchable={choices.length > 15} required allowDeselect={false}
                  value={r.peer || null} onChange={v => edit({ peer: v ?? '' })} />
                <BumbleCDNumberInput label="TCP and UDP port (0 for all)" min={0} max={65535} hideControls allowDecimal={false}
                  placeholder="0 for all ports" value={r.port} onChange={v => edit({ port: Number(v) })} />
                <BumbleCDNativeSelect label="Action" data={[{ value: 'deny', label: 'Deny' }, { value: 'allow', label: 'Allow' }]}
                  value={r.action} onChange={e => edit({ action: e.currentTarget.value as typeof r.action })} />
              </BumbleCDSimpleGrid>
              <BumbleCDGroup justify="flex-end">
                {g.rules.length > 1 && <BumbleCDButton variant="default" color="red" onClick={() => update(i, { rules: g.rules.filter((_, k) => j !== k) })}>Remove rule</BumbleCDButton>}
              </BumbleCDGroup>
            </BumbleCDStack>;
          })}
          <BumbleCDGroup justify="space-between">
            <BumbleCDButton variant="default" onClick={() => update(i, { rules: [...g.rules, newRule()] })}>Add rule</BumbleCDButton>
            <BumbleCDButton color="red" variant="default" onClick={() => setGroups(groups.filter((_, j) => i !== j))}>Remove group</BumbleCDButton>
          </BumbleCDGroup>
        </BumbleCDStack>
      </BumbleCDPaper>)}
      {error && <BumbleCDAlert color="red">{error}</BumbleCDAlert>}
      <BumbleCDGroup justify="space-between">
        <BumbleCDButton variant="default" onClick={() => setGroups([...groups, { name: '', direction: 'in', targets: [], rules: [newRule()] }])}>Add rule group</BumbleCDButton>
        <BumbleCDButton type="submit" loading={busy}>Save policies</BumbleCDButton>
      </BumbleCDGroup>
    </BumbleCDStack>
  </form>;
}

function Policies({ csrf }: { csrf: string }) {
  const { data, loading, error, reload } = useResource(path, schema);
  if (loading) return <LoadingState label="Loading policies" />;
  if (!data || error) return <ErrorState title="Policies unavailable" description={error?.message} onRetry={reload} />;
  return <PolicyEditor key={data.revision} data={data} csrf={csrf} reload={reload} />;
}

export function Topology({ networks, csrf }: { networks: Overlay[]; csrf?: string }) {
  const [open, setOpen] = useState<string | null>(null);
  return <BumbleCDAccordion variant="separated" value={open} onChange={setOpen}>
    <BumbleCDAccordion.Item value="map">
      <BumbleCDAccordion.Control>Network topology</BumbleCDAccordion.Control>
      <BumbleCDAccordion.Panel>
        <BumbleCDStack>
          <BumbleCDText size="sm">Configured network membership. Firewall rules may restrict connectivity.</BumbleCDText>
          {networks.map(n => <BumbleCDStack key={n.id} gap="xs">
            <BumbleCDGroup gap="xs"><Network size={18} aria-hidden /><BumbleCDText fw={600}>{n.name}</BumbleCDText></BumbleCDGroup>
            <BumbleCDStack className={styles.members} gap="xs">
              {n.services.map(s => <BumbleCDPaper withBorder px="sm" py="xs" key={s.id}>
                <BumbleCDGroup justify="space-between" gap="xs">
                  <Link to={'/apps/' + s.id + '/networks/'}>{n.owner === s.environment ? s.name.split(' / ').pop() : s.name}</Link>
                  <BumbleCDText size="xs" className="wg-mono">{s.dns}</BumbleCDText>
                </BumbleCDGroup>
              </BumbleCDPaper>)}
              {!n.services.length && <BumbleCDText size="sm">No services</BumbleCDText>}
            </BumbleCDStack>
          </BumbleCDStack>)}
        </BumbleCDStack>
      </BumbleCDAccordion.Panel>
    </BumbleCDAccordion.Item>
    {csrf && <BumbleCDAccordion.Item value="rules">
      <BumbleCDAccordion.Control>Network policies</BumbleCDAccordion.Control>
      <BumbleCDAccordion.Panel>{open === 'rules' && <Policies csrf={csrf} />}</BumbleCDAccordion.Panel>
    </BumbleCDAccordion.Item>}
  </BumbleCDAccordion>;
}
