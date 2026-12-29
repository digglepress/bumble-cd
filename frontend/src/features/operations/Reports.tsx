import { useEffect, useState } from 'react';
import { z } from 'zod';

import { request, useResource } from '@/lib/api/client';
import { ReplicaInput } from '@/features/monitoring/ReplicaInput';
import {
  BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDCard, BumbleCDCheckbox, BumbleCDGroup,
  BumbleCDNativeSelect, BumbleCDScrollArea, BumbleCDStack, BumbleCDText,
  BumbleCDTextInput, ErrorState, FormFieldGrid, LoadingState, Section,
} from '@/ui';
import type { Props } from './Operations';
import { RemotePanel } from './RemotePanel';
import classes from './Reports.module.css';

const path = 'operations/inspect/';
const budget = z.object({ id: z.number(), slug: z.string(), scope_id: z.number(), minimum_available: z.number() });
const policy = z.object({
  id: z.number(), admission_revision: z.number(), admission: z.object({
    health: z.boolean().optional(), memory: z.boolean().optional(), nonroot: z.boolean().optional(),
    backup: z.boolean().optional(), review: z.boolean().optional(), registries: z.string().array().optional(),
    signed: z.boolean().optional(), scan: z.boolean().optional(), hardened: z.boolean().optional(),
  }),
});
const event = z.object({ code: z.string(), message: z.string(), created_at: z.string() });
const inspection = z.object({
  telemetry: z.string().array().default([]),
  searches: z.object({
    id: z.number(), name: z.string(), scope: z.number().nullable(), query: z.string(),
    minutes: z.number(), severity: z.string(),
  }).array().default([]),
  policies: policy.array(), budgets: budget.array(),
  reviews: z.object({
    id: z.number(), scope: z.number(), name: z.string(), operation: z.string(), revision: z.string(), expires: z.string(),
  }).array().default([]),
  incidents: event.extend({
    id: z.number(), application__slug: z.string(), occurrences: z.number(),
    acknowledged_at: z.string().nullable(), resolved_at: z.string().nullable(),
  }).array(),
  recovery: z.object({
    schedule: z.object({
      next_run: z.string(), last_success_at: z.string().nullable(), rpo_hours: z.number().optional(),
      overdue: z.boolean().optional(), last_error: z.string().optional(), target_seconds: z.number().optional(),
      last_drill: z.object({ kind: z.string(), seconds: z.number(), at: z.string() }).nullish(),
    }).nullable(),
    archives: z.object({
      kind: z.string(), id: z.number(), name: z.string(), size: z.number(), created: z.string(),
      status: z.string(), remote: z.boolean(), message: z.string(), checked: z.string().nullable(),
    }).array(),
  }),
});
const report = z.object({
  ha: z.object({
    enabled: z.boolean(), postgres: z.boolean(), redis: z.boolean(),
    drill: z.object({ passed: z.boolean(), age: z.number() }).nullish(),
    workers: z.object({ name: z.string(), role: z.string(), age: z.number(), shared: z.boolean() }).array(),
  }).optional(),
  graph: z.object({
    id: z.number(), name: z.string(), health: z.string(), failures: z.number(), links: z.number().array(),
    networks: z.string().array().default([]), nodes: z.string().array().default([]),
    volumes: z.object({ name: z.string(), state: z.string(), node: z.string() }).array().default([]),
    domains: z.string().array(), sampled: z.string().nullable(), replicas: z.number().nullable(),
    desired: z.number().nullable(), cpu: z.number().nullable(), memory: z.number().nullable(), requests: z.number().nullable(),
  }).array().optional(),
  spans: z.object({ id: z.string(), parent: z.string(), name: z.string(), start: z.number(), duration: z.number() }).array().optional(),
  events: event.array().optional(),
  lines: z.object({ name: z.string(), text: z.string() }).array().optional(), after: z.number().nullish(),
  volumes: z.string().array().optional(),
  capacity: z.object({
    nodes: z.number(), cpu: z.number(), memory: z.number(), free_cpu: z.number(), free_memory: z.number(),
    managers: z.object({ name: z.string(), leader: z.boolean(), state: z.string() }).array(),
    affected: z.object({ name: z.string(), count: z.number() }).array(),
  }).optional(),
  budgets: z.object({ id: z.number(), name: z.string(), remaining: z.number(), minimum: z.number(), blocked: z.boolean() }).array().optional(),
});
type ReportProps = Props & { tab: string };
const date = (at?: string | null) => at ? new Date(at).toLocaleString() : 'Never';
const choices = (rows: { id: number | string; name: string }[]) => rows.map(r => ({ value: String(r.id), label: r.name }));

function Policies({ data, send, busy, info }: Props & { info: z.infer<typeof inspection> }) {
  const [scope, setScope] = useState(String(data.environments[0]?.id ?? ''));
  const [service, setService] = useState('');
  const [minimum, setMinimum] = useState<number | string>();
  const current = info.policies.find(p => String(p.id) === scope);
  const services = info.budgets.filter(b => String(b.scope_id) === scope);
  const selected = services.find(b => String(b.id) === service) ?? services[0];
  if (!current) return <BumbleCDText>Create an environment to set policies.</BumbleCDText>;
  const rules = current.admission;
  const pending = info.reviews.filter(item => item.scope === current.id);
  return <>
    <Section title="Deployment requirements" hint="Changes apply to future deployments in this environment.">
      <BumbleCDCard><form key={scope} onSubmit={e => {
        e.preventDefault();
        send({ action: 'admission', id: current.id, revision: current.admission_revision,
          ...Object.fromEntries(new FormData(e.currentTarget)) }, 'Replace the deployment requirements for this environment?');
      }}>
        <BumbleCDStack>
          <FormFieldGrid>
            <BumbleCDNativeSelect label="Environment" description="Applies to all services here." data={choices(data.environments)}
              value={scope} onChange={e => { setScope(e.currentTarget.value); setService(''); setMinimum(undefined); }} />
            <BumbleCDTextInput name="registries" label="Approved registries" description="Leave blank to allow any registry."
              placeholder="docker.io, ghcr.io" defaultValue={rules.registries?.join(', ')} />
          </FormFieldGrid>
          <FormFieldGrid>
            <BumbleCDCheckbox name="health" label="Require a health check" description="Accepts a readiness probe or a health command." defaultChecked={rules.health} />
            <BumbleCDCheckbox name="memory" label="Require memory limits" description="Includes companion and lifecycle containers." defaultChecked={rules.memory} />
            <BumbleCDCheckbox name="backup" label="Require database backups" description="Checks for an active instance schedule." defaultChecked={rules.backup} />
            <BumbleCDCheckbox name="nonroot" label="Require a non-root UID" description="Blocks workloads with auxiliary steps." defaultChecked={rules.nonroot} />
            <BumbleCDCheckbox name="review" label="Require Owner approval" description="Hold deployments and rollbacks for review for up to 24 hours. Blocks staged deployments." defaultChecked={rules.review} />
            <BumbleCDCheckbox name="scan" label="Block critical vulnerabilities" description="Requires Trivy on the Swarm worker and a single pinned image." defaultChecked={rules.scan} />
            <BumbleCDCheckbox name="signed" label="Verify image signatures" description="Requires Cosign and a trusted public key on the Swarm worker." defaultChecked={rules.signed} />
            <BumbleCDCheckbox name="hardened" label="Restrict containers" description="Require a non-root UID, drop all capabilities and use a read-only root filesystem." defaultChecked={rules.hardened} />
          </FormFieldGrid>
          <BumbleCDGroup><BumbleCDButton type="submit" loading={busy}>Save requirements</BumbleCDButton></BumbleCDGroup>
        </BumbleCDStack>
      </form></BumbleCDCard>
    </Section>
    {pending.length > 0 && <Section title="Awaiting approval" hint="Review the queued revision before it runs.">
      <BumbleCDStack>{pending.map(item => <BumbleCDCard key={item.id}>
        <BumbleCDGroup justify="space-between">
          <div>
            <BumbleCDText fw={600}>#{item.id} · {item.name} · {item.operation}</BumbleCDText>
            <BumbleCDText size="sm" className={classes.wrap}>{item.revision}</BumbleCDText>
            <BumbleCDText size="xs">Expires {new Date(item.expires).toLocaleString()}</BumbleCDText>
          </div>
          <BumbleCDGroup>
            <BumbleCDButton variant="default" disabled={busy} onClick={() => send({ action: 'reject', id: item.id }, `Reject deployment #${item.id}?`)}>Reject</BumbleCDButton>
            <BumbleCDButton disabled={busy} onClick={() => send({ action: 'approve', id: item.id }, `Run deployment #${item.id} for ${item.name}?`)}>Approve</BumbleCDButton>
          </BumbleCDGroup>
        </BumbleCDGroup>
      </BumbleCDCard>)}</BumbleCDStack>
    </Section>}
    {selected && <Section title="Disruption budget" hint="Keep enough replicas running during node maintenance.">
      <BumbleCDCard><form key={selected.id} onSubmit={e => {
        e.preventDefault();
        send({ action: 'budget', id: selected.id, minimum: Number(new FormData(e.currentTarget).get('minimum')) });
      }}>
        <BumbleCDStack>
          <FormFieldGrid>
            <BumbleCDNativeSelect label="Service" description="In the selected environment." value={String(selected.id)}
              data={choices(services.map(s => ({ id: s.id, name: s.slug })))} onChange={e => { setService(e.currentTarget.value); setMinimum(undefined); }} />
            <ReplicaInput name="minimum" label="Minimum available" description="Set to zero to disable the budget."
              min={0} max={100} disabled={busy} value={minimum ?? selected.minimum_available} onChange={setMinimum} />
          </FormFieldGrid>
          <BumbleCDGroup><BumbleCDButton variant="default" type="submit" loading={busy}>Save budget</BumbleCDButton></BumbleCDGroup>
        </BumbleCDStack>
      </form></BumbleCDCard>
    </Section>}
  </>;
}

export function Reports(props: ReportProps) {
  const { data, tab, csrf, busy, send } = props;
  const { data: info, loading, error, reload } = useResource(path, inspection);
  const [result, setResult] = useState<z.infer<typeof report>>();
  const [failure, setFailure] = useState('');
  const [pending, setPending] = useState(false);
  const [follow, setFollow] = useState(false);
  const [searchId, setSearchId] = useState('');
  const [focus, setFocus] = useState<number>();
  const [resource, setResource] = useState('');
  const [step, setStep] = useState(0);
  const saved = info?.searches.find(row => String(row.id) === searchId);
  const [filters, setFilters] = useState<Record<string, unknown>>({});
  const checking = tab === 'recovery' && info?.recovery.archives.some(a => ['queued', 'running'].includes(a.status));
  useEffect(() => {
    if (!checking) return;
    const timer = window.setTimeout(reload, 5000);
    return () => window.clearTimeout(timer);
  }, [checking, info, reload]);
  useEffect(() => {
    if (!follow || pending || filters.report !== 'logs') return;
    const timer = window.setTimeout(() => {
      if (!document.hidden) void inspect(filters, true);
      else setFollow(false);
    }, 10000);
    return () => window.clearTimeout(timer);
  }, [follow, filters, pending]);
  async function inspect(body: Record<string, unknown>, refreshing = false) {
    if (!refreshing) setResult(undefined);
    setFailure('');
    setPending(true);
    setFilters(body);
    try { setResult(await request(path, report, undefined, { body, csrf })); }
    catch (e) { setFollow(false); setFailure(e instanceof Error ? e.message : 'Report unavailable.'); }
    finally { setPending(false); }
  }
  if (error) return <ErrorState description={error.message} onRetry={reload} />;
  if (loading || !info) return <LoadingState />;
  const { recovery, incidents } = info;
  const drill = recovery.schedule?.last_drill;
  const graph = result?.graph;
  const setup = [
    ['Database', 'Back up SQLite and restore into a shared PostgreSQL database. Configure BUMBLECD_DATABASE_URL on each manager.', result?.ha?.postgres],
    ['Queue', 'Set BUMBLECD_REDIS_URL to the same private Redis instance on each manager.', result?.ha?.redis],
    ['Shared storage', 'Mount the same BUMBLECD_DATA_DIR. Set BUMBLECD_SHARED_DATA=1 and BUMBLECD_HA=1. Start workers on separate managers.', (result?.ha?.workers.length ?? 0) >= 2 && result?.ha?.workers.every(w => w.shared && w.age < 30)],
    ['Failover', 'Verify a single leader and a standby. Run python manage.py ha_drill on a manager to test process loss.', result?.ha?.workers.filter(w => w.role === 'leader').length === 1 && result.ha.workers.some(w => w.role === 'standby') && result.ha.drill?.passed],
  ] as const;
  const currentStep = setup[step]!;
  const active = graph?.find(node => node.id === focus);
  const spans = result?.spans ?? [];
  const duration = Math.max(1, ...spans.map(s => s.start + s.duration));
  return <>
    {failure && <BumbleCDAlert color="red">{failure}</BumbleCDAlert>}
    {tab === 'policies' && <Policies {...props} info={info} />}
    {tab === 'topology' && <Section title="Service dependencies" hint="Explore declared dependencies, connected databases and the latest available Swarm readings.">
      <BumbleCDCard><form onSubmit={e => {
        e.preventDefault();
        setFocus(undefined);
        setResource('');
        void inspect({ report: 'topology', scope: new FormData(e.currentTarget).get('scope') });
      }}><BumbleCDGroup align="end">
        <BumbleCDNativeSelect name="scope" label="Environment" description="Show services from one environment." data={choices(data.environments)} required />
        <BumbleCDButton type="submit" loading={pending}>Show dependencies</BumbleCDButton>
        {active && <BumbleCDButton variant="default" onClick={() => setFocus(undefined)}>Show all services</BumbleCDButton>}
      </BumbleCDGroup></form></BumbleCDCard>
      {graph?.length === 0 && <BumbleCDText>No services in this environment.</BumbleCDText>}
      {resource && <BumbleCDButton variant="default" onClick={() => setResource('')}>Clear filter · {resource}</BumbleCDButton>}
      {graph?.filter(n => resource ? [...n.networks, ...n.nodes].includes(resource)
        : !active || n === active || n.links.includes(active.id) || active.links.includes(n.id)).map(node =>
        <BumbleCDCard key={node.id}><BumbleCDStack gap="xs">
          <BumbleCDGroup>
            {node.domains.map(domain => <BumbleCDText size="sm" key={domain}>{domain} →</BumbleCDText>)}
            <BumbleCDButton variant={active === node ? 'filled' : 'outline'} onClick={() => { setResource(''); setFocus(node.id); }}>{node.name}</BumbleCDButton>
            {[...node.networks, ...node.nodes].map(value => <BumbleCDButton key={value} size="xs" variant="subtle"
              onClick={() => { setResource(value); setFocus(undefined); }}>{node.networks.includes(value) ? 'Network' : 'Pinned node'} · {value}</BumbleCDButton>)}
            {node.volumes.map(v => <BumbleCDBadge key={v.name}>Volume · {v.name} · {v.state}</BumbleCDBadge>)}
            <BumbleCDBadge>{node.health}</BumbleCDBadge>
            {node.links.map(id => <BumbleCDButton key={id} variant="default" disabled={!graph.some(n => n.id === id)}
              onClick={() => { setFocus(id); setResource(''); }}>→ {graph.find(n => n.id === id)?.name ?? 'Missing service'}</BumbleCDButton>)}
          </BumbleCDGroup>
          <BumbleCDText size="sm">{node.replicas ?? '—'} / {node.desired ?? '—'} replicas · {node.cpu ?? '—'} mCPU · {node.memory ?? '—'} MiB · {node.requests ?? '—'} req/s · {node.failures} open incidents</BumbleCDText>
          <BumbleCDText size="xs">Last sample · {date(node.sampled)}</BumbleCDText>
        </BumbleCDStack></BumbleCDCard>)}
    </Section>}
    {tab === 'logs' && info.telemetry.includes('tempo') && <Section title="Request trace" hint="View up to 500 spans from Tempo, in order of start time.">
      <form onSubmit={e => {
        e.preventDefault();
        setFollow(false);
        void inspect({ report: 'tempo', trace: new FormData(e.currentTarget).get('trace') });
      }}><BumbleCDGroup align="end">
        <BumbleCDTextInput name="trace" label="Trace ID" description="32 hexadecimal characters from your application logs." required />
        <BumbleCDButton type="submit" loading={pending}>Load trace</BumbleCDButton>
      </BumbleCDGroup></form>
      {spans.length > 0 && <BumbleCDCard><BumbleCDStack gap="xs">
        {spans.map(s => <div key={s.id}>
          <BumbleCDText size="sm" className={classes.wrap}>{s.name} · +{s.start} ms · {s.duration} ms</BumbleCDText>
          <svg width="100%" height="6" aria-hidden="true">
            <rect x={100 * s.start / duration + '%'} width={100 * s.duration / duration + '%'} height="6" rx="3" fill="var(--mantine-primary-color-filled)" />
          </svg>
        </div>)}
      </BumbleCDStack></BumbleCDCard>}
    </Section>}
    {tab === 'remote' && <RemotePanel targets={data.remote_swarms} csrf={csrf} />}
    {tab === 'logs' && <Section title="Cluster logs" hint="Search recent output from five services at a time. Each result shows up to 100 matching lines.">
      {info.searches.length > 0 && <BumbleCDGroup align="end">
        <BumbleCDNativeSelect label="Saved search" description="Load filters saved to your account."
          value={searchId} disabled={pending || busy} data={[{ value: '', label: 'New search' }, ...choices(info.searches)]}
          onChange={e => { setSearchId(e.currentTarget.value); setResult(undefined); setFollow(false); setFilters({}); }} />
        {saved && <BumbleCDButton variant="default" disabled={busy || pending}
          onClick={() => send({ action: 'remove', id: saved.id }, 'Remove this saved search?')}>Remove search</BumbleCDButton>}
      </BumbleCDGroup>}
      <BumbleCDCard><form key={searchId} onSubmit={e => {
        e.preventDefault();
        const { name, ...values } = Object.fromEntries(new FormData(e.currentTarget));
        if ((e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'save') {
          send({ action: 'save', name, ...values });
          return;
        }
        void inspect({ report: 'logs', ...values });
      }}>
        <BumbleCDStack>
          <FormFieldGrid>
            <BumbleCDNativeSelect name="scope" label="Environment" description="Limit the search to one environment." defaultValue={saved?.scope ?? ''}
              data={[{ value: '', label: 'All environments' }, ...choices(data.environments)]} />
            <BumbleCDTextInput name="query" label="Contains" description="Case-insensitive text match." placeholder="timeout" maxLength={128} defaultValue={saved?.query} />
            <BumbleCDNativeSelect name="minutes" label="Time range" description="Filters the latest 200 timestamped lines." defaultValue={saved?.minutes}
              data={['Recent tail', 'Last 5 minutes', 'Last 15 minutes', 'Last hour', 'Last day'].map((label, i) =>
                ({ label, value: String([0, 5, 15, 60, 1440][i]) }))} />
            <BumbleCDNativeSelect name="severity" label="JSON level" description="Matches the level or severity field." defaultValue={saved?.severity}
              data={[{ value: '', label: 'All lines' }, 'debug', 'info', 'warning', 'error', 'critical']} />
            <BumbleCDTextInput name="name" label="Search name" description="Only needed to save a copy of these filters." maxLength={60} />
            <BumbleCDCheckbox label="Follow results" description="Refresh this page of results every 10 seconds."
              checked={follow} onChange={e => setFollow(e.currentTarget.checked)} />
          </FormFieldGrid>
          <BumbleCDGroup>
            <BumbleCDButton type="submit" loading={pending} disabled={busy}>Search logs</BumbleCDButton>
            <BumbleCDButton type="submit" value="save" variant="default" disabled={pending || busy}>Save search</BumbleCDButton>
          </BumbleCDGroup>
        </BumbleCDStack>
      </form></BumbleCDCard>
      {info.telemetry.includes('loki') && <BumbleCDCard><form onSubmit={e => {
        e.preventDefault();
        setFollow(false);
        void inspect({ report: 'loki', ...Object.fromEntries(new FormData(e.currentTarget)) });
      }}><BumbleCDGroup align="end">
        <BumbleCDTextInput name="query" label="Search retained logs" description="Literal text across the configured Loki streams." required />
        <BumbleCDNativeSelect name="minutes" label="Look back" description="Up to 100 matching lines." data={[
          { value: '15', label: '15 minutes' }, { value: '60', label: '1 hour' }, { value: '1440', label: '24 hours' },
        ]} />
        <BumbleCDButton type="submit" variant="default" loading={pending}>Search Loki</BumbleCDButton>
      </BumbleCDGroup></form></BumbleCDCard>}
      {result?.lines?.map((line, index) => <BumbleCDCard key={line.name + index}>
        <BumbleCDText fw={600}>{line.name}</BumbleCDText>
        <BumbleCDScrollArea.Autosize mah={340}><pre>{line.text || 'No matching lines.'}</pre></BumbleCDScrollArea.Autosize>
      </BumbleCDCard>)}
      {result?.lines?.length === 0 && <BumbleCDText>No matching log streams.</BumbleCDText>}
      {result?.after && <BumbleCDButton variant="default" disabled={pending} onClick={() => void inspect({ ...filters, after: result.after })}>Next services</BumbleCDButton>}
    </Section>}
    {tab === 'recovery' && <>
      <Section title="High availability" hint="Check the shared database, queue and worker heartbeats before planning a failover.">
        <BumbleCDCard><BumbleCDStack>
          <BumbleCDGroup><BumbleCDButton variant="default" loading={pending} onClick={() => void inspect({ report: 'ha' })}>Check readiness</BumbleCDButton></BumbleCDGroup>
          {result?.ha && <>
            <BumbleCDGroup>{setup.map(([label, , ok], i) => <BumbleCDButton key={label} size="xs"
              variant={i === step ? 'filled' : 'default'} onClick={() => setStep(i)}>{i + 1}. {label}{ok ? ' ✓' : ''}</BumbleCDButton>)}</BumbleCDGroup>
            <BumbleCDText>{currentStep[1]}</BumbleCDText>
            {step < setup.length - 1 && <BumbleCDGroup><BumbleCDButton variant="default" onClick={() => setStep(step + 1)}>Next step</BumbleCDButton></BumbleCDGroup>}
            {result.ha.workers.map(w => <BumbleCDText key={w.name} className={classes.wrap}>{w.name} · {w.role} · {w.age}s ago · {w.shared ? 'Shared file verified' : 'Check data mount'}</BumbleCDText>)}
            {!result.ha.workers.length && <BumbleCDText>No recent HA heartbeats.</BumbleCDText>}
            {result.ha.enabled && <BumbleCDText>Standby election drill · {result.ha.drill
              ? `${result.ha.drill.passed ? 'Passed' : 'Failed'} ${result.ha.drill.age}s ago`
              : 'Waiting for a standby worker'}</BumbleCDText>}
          </>}
        </BumbleCDStack></BumbleCDCard>
      </Section>
      <Section title="Maintenance preview" hint="Check budgets and named volumes on a node before draining it from Servers.">
        <BumbleCDCard><form onSubmit={e => {
          e.preventDefault();
          void inspect({ report: 'drain', node: new FormData(e.currentTarget).get('node') });
        }}>
          <BumbleCDStack>
            <FormFieldGrid><BumbleCDNativeSelect name="node" required label="Node" disabled={pending} onChange={() => setResult(undefined)} description="Only ready nodes are listed."
              data={choices(data.nodes)} /></FormFieldGrid>
            <BumbleCDGroup><BumbleCDButton type="submit" loading={pending}>Check impact</BumbleCDButton></BumbleCDGroup>
            {result?.capacity && <Capacity data={result.capacity} />}
            {result?.volumes && <BumbleCDText>Named volumes · {result.volumes.join(', ') || 'None'}</BumbleCDText>}
            {result?.budgets?.length === 0 && <BumbleCDText>No protected replicas on this node.</BumbleCDText>}
            {result?.budgets?.map(b => <BumbleCDGroup key={b.id}>
              <BumbleCDBadge color={b.blocked ? 'red' : 'green'}>{b.blocked ? 'Blocked' : 'Within budget'}</BumbleCDBadge>
              <BumbleCDText>{b.name} · {b.remaining} remaining · minimum {b.minimum}</BumbleCDText>
            </BumbleCDGroup>)}
          </BumbleCDStack>
        </form></BumbleCDCard>
      </Section>
      <Section title="Recovery archives" hint="Verify the stored size and checksum without restoring data. Remote checks download a temporary copy.">
        <BumbleCDText size="sm">{recovery.schedule ? 'Control plane · Last success ' + date(recovery.schedule.last_success_at) +
          ' · Next backup ' + date(recovery.schedule.next_run) : 'Control-plane backups are not scheduled.'}</BumbleCDText>
        {recovery.schedule?.overdue && <BumbleCDAlert color="yellow">No successful backup in the last {recovery.schedule.rpo_hours} hours.</BumbleCDAlert>}
        {recovery.schedule?.last_error && <BumbleCDAlert color="red">{recovery.schedule.last_error}</BumbleCDAlert>}
        {drill && <BumbleCDText size="sm">{drill.kind} · {date(drill.at)} · {drill.seconds}s
          {drill.kind === 'SQLite restore' && ` · Recovery target ${recovery.schedule?.target_seconds}s`}</BumbleCDText>}
        {!recovery.archives.length && <BumbleCDText>No database backups or volume snapshots available.</BumbleCDText>}
        {recovery.archives.map(a => <BumbleCDCard key={a.kind + a.id}>
          <BumbleCDGroup justify="space-between">
            <BumbleCDStack gap="xs">
              <BumbleCDText fw={600}>{a.name} · {a.kind} #{a.id}</BumbleCDText>
              <BumbleCDText size="sm">{date(a.created)} · {a.remote ? 'S3' : 'Local'} · {a.size.toLocaleString()} bytes</BumbleCDText>
              {a.checked && <BumbleCDText size="sm">{date(a.checked)} · {a.message}</BumbleCDText>}
            </BumbleCDStack>
            <BumbleCDGroup>
              <BumbleCDBadge>{a.status}</BumbleCDBadge>
              <BumbleCDButton variant="default" disabled={busy || ['running', 'queued'].includes(a.status)}
                onClick={() => send({ action: 'verify', kind: a.kind, id: a.id })}>Verify archive</BumbleCDButton>
            </BumbleCDGroup>
          </BumbleCDGroup>
        </BumbleCDCard>)}
      </Section>
    </>}
    {tab === 'incidents' && <Section title="Service incidents" hint="Repeated reconciliation errors are grouped by service and close after a healthy check.">
      {!incidents.length && <BumbleCDText>No service incidents recorded.</BumbleCDText>}
      {incidents.map(row => <BumbleCDCard key={row.id}>
        <BumbleCDStack>
          <BumbleCDGroup>
            <BumbleCDText fw={600}>{row.application__slug} · {row.code}</BumbleCDText>
            <BumbleCDBadge>{row.resolved_at ? 'Resolved' : row.acknowledged_at ? 'Acknowledged' : 'Open'}</BumbleCDBadge>
          </BumbleCDGroup>
          <BumbleCDText>{row.message}</BumbleCDText>
          <BumbleCDText size="sm">{date(row.created_at)} · {row.occurrences} occurrences</BumbleCDText>
          <BumbleCDGroup>
            <BumbleCDButton variant="default" loading={pending && filters.id === row.id} disabled={pending}
              onClick={() => void inspect({ report: 'timeline', id: row.id })}>Timeline</BumbleCDButton>
            {!row.resolved_at && !row.acknowledged_at && <BumbleCDButton variant="default" disabled={busy}
              onClick={() => send({ action: 'acknowledge', id: row.id })}>Acknowledge</BumbleCDButton>}
          </BumbleCDGroup>
          {filters.id === row.id && result?.events?.map((ev, i) =>
            <BumbleCDText size="sm" key={i}>{date(ev.created_at)} · {ev.code} · {ev.message}</BumbleCDText>)}
        </BumbleCDStack>
      </BumbleCDCard>)}
    </Section>}
  </>;
}

function Capacity({ data }: { data: NonNullable<z.infer<typeof report>['capacity']> }) {
  const short = !data.nodes || data.cpu > data.free_cpu || data.memory > data.free_memory;
  return <BumbleCDStack gap="xs">
    <BumbleCDText fw={600}>Affected workloads</BumbleCDText>
    {data.affected.map(row => <BumbleCDText key={row.name}>{row.name} · {row.count} tasks</BumbleCDText>)}
    {data.affected.length === 0 && <BumbleCDText>No active tasks on this node.</BumbleCDText>}
    <BumbleCDText>Reserved here · {Math.ceil(data.cpu)} mCPU · {Math.ceil(data.memory)} MiB</BumbleCDText>
    <BumbleCDText>Unreserved on {data.nodes} other nodes · {Math.floor(data.free_cpu)} mCPU · {Math.floor(data.free_memory)} MiB</BumbleCDText>
    {short && <BumbleCDAlert color="yellow">Other active nodes may lack capacity. Review reservations before draining.</BumbleCDAlert>}
    <BumbleCDText size="sm">The estimate excludes placement constraints and local storage requirements.</BumbleCDText>
    {data.managers.map(node => <BumbleCDText key={node.name}>{node.leader ? 'Leader' : 'Manager'} · {node.name} · {node.state}</BumbleCDText>)}
  </BumbleCDStack>;
}
