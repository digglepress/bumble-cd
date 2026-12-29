import { useEffect, useState, type ReactNode } from 'react';
import { RefreshCw } from 'lucide-react';
import { Link, useSearchParams } from 'react-router-dom';
import { z } from 'zod';
import { Reports } from './Reports';
import { KubernetesStatus } from './KubernetesStatus';

import { errorDescription, request, useResource } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  ConfirmDialog, ErrorState, FormFieldGrid, LoadingState, PageHeader, Section, StatusBadge,
  BumbleCDAlert, BumbleCDButton, BumbleCDCard, BumbleCDCheckbox, BumbleCDGroup, BumbleCDNativeSelect, BumbleCDNumberInput,
  BumbleCDDivider, BumbleCDPasswordInput, BumbleCDSimpleGrid, BumbleCDStack, BumbleCDText, BumbleCDTextarea, BumbleCDTextInput,
} from '@/ui';

const named = z.object({ id: z.number(), name: z.string() });
const dated = z.object({ id: z.number(), created_at: z.string() });
const setting = named.extend({
  scope: z.string(), secret: z.boolean(), versions: dated.extend({ expires_at: z.string().nullish() }).array(),
  references: z.object({ id: z.number(), service_id: z.number(), target: z.string() }).array(),
});
const volume = named.extend({
  state: z.string(), driver: z.string(), node: z.string(), service: z.number().nullable(), target: z.string(),
  provisioning: z.boolean(), generation: z.number(), usage: z.number().nullable(), managed: z.boolean().optional(),
  size_gib: z.number().nullish(), capacity: z.number().nullish(),
  monitor: z.boolean().optional(), measured_at: z.string().nullish(),
  archives: dated.extend({ size: z.number(), storage_connection__name: z.string().nullish() }).array(),
});
const stateful = named.extend({
  scope: z.number(), revision: z.number(), desired: z.number(), state: z.string(), image: z.string(), message: z.string(),
  members: named.extend({ ordinal: z.number(), volume: z.string(), node: z.string(), state: z.string(), storage: z.string() }).array(),
});
const cluster = z.object({
  name: z.string(), engine: z.string(), state: z.string(), checked: z.string().nullable(), fresh: z.boolean(),
  message: z.string(), revision: z.number(),
  members: z.object({ name: z.string(), role: z.string(), healthy: z.boolean(), status: z.string(), lag: z.string(), action: z.string() }).array(),
});
const stack = named.extend({
  drift: z.object({ name: z.string(), fields: z.string().array() }).array().default([]),
  history: dated.extend({ applied_at: z.string().nullable(), revision: z.string() }).array().default([]),
  scope: z.number(), target: z.string(), plan: z.number().nullable(), applied: z.boolean(), message: z.string(),
  repository: z.string(), revision: z.string(), automatic: z.boolean(), checked: z.string().nullable(),
  preview: z.object({
    name: z.string(), image: z.string(), action: z.string(), replicas: z.number(), domains: z.string().array(),
    resources: z.string().array().default([]),
  }).array(),
  deployments: z.object({ id: z.number(), application_id: z.number(), state: z.string() }).array(),
});
const rollout = z.object({
  id: z.number(), application_id: z.number(), baseline_id: z.number(), candidate_id: z.number(),
  state: z.string(), weight: z.number(), requested: z.number(), message: z.string(), finished: z.boolean(),
});
const listing = z.object({
  destinations_kube: z.string().array().default([]),
  remote_swarms: z.string().array().default([]),
  services: named.array(), projects: named.array(), environments: named.array(),
  connections: named.extend({ kind: z.string(), host: z.string() }).array(),
  nodes: z.object({ id: z.string(), name: z.string() }).array(), drivers: z.string().array(),
  ha: z.boolean(), kubernetes: z.boolean(), settings: setting.array(), volumes: volume.array(),
  stacks: stack.array(), rollouts: rollout.array(),
  classes: z.object({ name: z.string(), backend: z.string(), sized: z.boolean() }).array().default([]),
  destinations: named.array().default([]), stateful: stateful.array().default([]), clusters: cluster.array().default([]),
});
const result = z.object({ message: z.string() });
const tabs = {
  settings: 'Shared values', volumes: 'Volumes', stateful: 'Stateful', clusters: 'Database HA',
  stacks: 'Stack plans', rollouts: 'Staged deployments', policies: 'Policies',
  recovery: 'Recovery', incidents: 'Incidents', logs: 'Cluster logs',
  topology: 'Topology', remote: 'Remote Swarms',
};
type Tab = keyof typeof tabs;
type Data = z.infer<typeof listing>;
type Change = Record<string, unknown>;
export type Props = { data: Data; csrf: string; busy: boolean; send: (change: Change, confirm?: string) => void };
type Choice = { id: number | string; name: string };

function Select({ name, label, description, options, initial }: {
  name: string; label: string; description: string; options: Choice[]; initial?: string;
}) {
  return <BumbleCDNativeSelect required name={name} label={label} description={description} defaultValue={initial}
    data={[{ value: '', label: options.length ? 'Select…' : 'None available' },
      ...options.map(row => ({ value: String(row.id), label: row.name }))]} />;
}

function Action({ send, busy, change, label, children, confirm }: Pick<Props, 'send' | 'busy'> & {
  change: Change; label: string; children?: ReactNode; confirm?: string;
}) {
  return <form onSubmit={event => {
    event.preventDefault();
    const values: Change = { ...change };
    for (const [key, value] of new FormData(event.currentTarget)) {
      if (typeof value !== 'string') continue;
      if (!value && ['size_gib', 'destination'].includes(key)) continue;
      values[key] = ['service', 'weight', 'connection', 'threshold', 'restore', 'archive', 'replicas', 'port', 'registry', 'size_gib', 'destination'].includes(key)
        ? Number(value) : ['secret', 'deploy', 'automatic'].includes(key) ? true : value;
    }
    send(values, confirm);
  }}>
    <BumbleCDStack gap="md">
      {children}
      <BumbleCDGroup><BumbleCDButton type="submit" variant={['create', 'start', 'apply', 'plan'].includes(String(change.action)) ? undefined : 'default'} disabled={busy}>{label}</BumbleCDButton></BumbleCDGroup>
    </BumbleCDStack>
  </form>;
}

function selectService(data: Data) {
  return <Select label="Service" description="Choose a Git or image service." name="service" options={data.services} />;
}

function Redeploy() {
  return <BumbleCDCheckbox name="deploy" label="Redeploy affected services now" />;
}

function Settings({ data, ...actions }: Props) {
  const scopes = [{ id: 'global', name: 'All projects' },
    ...data.projects.map(row => ({ id: 'project:' + row.id, name: row.name })),
    ...data.environments.map(row => ({ id: 'environment:' + row.id, name: row.name }))];
  const value = <BumbleCDPasswordInput required autoComplete="new-password" name="value" placeholder="Enter a new value" label="Value" description="Encrypted and hidden after saving." />;
  return <>
    <Section title="Share a value" hint="Only services you connect can use this value. Each rotation creates a version.">
      <BumbleCDCard><Action {...actions} change={{ action: 'create' }} label="Save value">
        <FormFieldGrid>
          <BumbleCDTextInput name="name" placeholder="API_TOKEN" label="Name" description="Use a key such as API_TOKEN." required />
          <Select name="scope" label="Scope" description="Limit which services can connect." options={scopes} />
          {value}
        </FormFieldGrid>
        <BumbleCDCheckbox name="secret" label="Mark as a secret" defaultChecked />
      </Action></BumbleCDCard>
    </Section>
    {data.settings.map(item => {
      const [current, ...history] = item.versions;
      if (!current) return null;
      const base = { id: item.id, version: current.id };
      return <Section key={item.id} title={item.name} hint={(item.secret ? 'Secret' : 'Configuration') + ' · ' +
        scopes.find(s => s.id === item.scope)?.name + ' · Updated ' + new Date(current.created_at).toLocaleString()}>
        <BumbleCDCard><BumbleCDStack gap="lg">
          {current.expires_at && <BumbleCDText size="sm">Expires {new Date(current.expires_at).toLocaleString()}</BumbleCDText>}
          {item.references.map(ref => <BumbleCDGroup key={ref.id} justify="space-between">
            <BumbleCDText size="sm">{data.services.find(a => a.id === ref.service_id)?.name} · {ref.target}</BumbleCDText>
            <Action {...actions} label="Disconnect" change={{ ...base, action: 'unbind', reference: ref.id }} confirm="Remove this reference on the next deployment?" />
          </BumbleCDGroup>)}
          <BumbleCDDivider />
          <BumbleCDText fw={600} size="sm">New service connection</BumbleCDText>
          <Action {...actions} change={{ ...base, action: 'bind' }} label="Connect service">
            <FormFieldGrid>
              {selectService(data)}
              <BumbleCDTextInput name="target" required label="Variable or file" description="Enter a key or a path under /run/secrets/." defaultValue={item.name} />
            </FormFieldGrid>
            <Redeploy />
          </Action>
          <BumbleCDDivider />
          <BumbleCDText fw={600} size="sm">Value rotation</BumbleCDText>
          <Action {...actions} change={{ ...base, action: 'rotate' }} label="Rotate value">
            <FormFieldGrid>{value}</FormFieldGrid><Redeploy />
          </Action>
          {!!history.length && <Action {...actions} change={{ ...base, action: 'restore' }} label="Restore version" confirm="Make this version current?">
            <FormFieldGrid><Select name="restore" label="Previous version" description="Restore as a new revision."
              options={history.map(v => ({ id: v.id, name: '#' + v.id + ' · ' + new Date(v.created_at).toLocaleString() }))} /></FormFieldGrid>
            <Redeploy />
          </Action>}
          {!item.references.length && <Action {...actions} change={{ ...base, action: 'delete' }} label="Delete value"
            confirm="Delete all versions of this value? Deployment history remains available." />}
        </BumbleCDStack></BumbleCDCard>
      </Section>;
    })}
  </>;
}

function Stateful({ data, ...actions }: Props) {
  const [params] = useSearchParams();
  const scope = params.get('scope') ?? '';
  return <>
    {data.stateful.filter(group => !scope || String(group.scope) === scope).map(group => {
      const base = { id: group.id, revision: group.revision };
      const running = group.members.filter(m => m.state === 'healthy').length;
      return <Section key={group.id} title={group.name} hint={[data.environments.find(e => e.id === group.scope)?.name, group.image].join(' · ')}>
        <BumbleCDCard><BumbleCDStack gap="md">
          <BumbleCDGroup><StatusBadge state={group.state} /><BumbleCDText fw={600}>{running} / {group.desired} healthy</BumbleCDText>
            <BumbleCDText size="sm">{group.message}</BumbleCDText></BumbleCDGroup>
          {group.members.map(member => <BumbleCDStack key={member.id} gap="xs">
            <BumbleCDDivider />
            <BumbleCDSimpleGrid cols={{ base: 1, md: 3 }} verticalSpacing="xs">
            <BumbleCDGroup>
              <BumbleCDButton variant="default" component={Link} to={'/apps/' + member.id + '/'}>{member.name}</BumbleCDButton>
              <StatusBadge state={member.state} />
            </BumbleCDGroup>
            <BumbleCDGroup><BumbleCDText size="sm">{data.nodes.find(n => n.id === member.node)?.name ?? member.node}</BumbleCDText></BumbleCDGroup>
            <BumbleCDGroup><BumbleCDText size="sm">{member.volume}</BumbleCDText><StatusBadge state={member.storage} /></BumbleCDGroup>
            </BumbleCDSimpleGrid>
          </BumbleCDStack>)}
          {group.state !== 'applying' && <>
            <BumbleCDDivider />
            <Action {...actions} label="Apply replica count" change={{ ...base, action: 'scale' }}
              confirm="Start or stop members in order? Stopped members keep their volumes.">
              <FormFieldGrid><BumbleCDNumberInput required name="replicas" defaultValue={group.desired} allowDecimal={false}
                label="Desired replicas" description="Use zero to stop every member. Set the count again to retry." min={0} max={20} /></FormFieldGrid>
            </Action>
            {!!group.desired && <Action {...actions} label="Redeploy in order" change={{ ...base, action: 'redeploy' }}
              confirm="Redeploy each active member with its saved service settings, waiting for health between deployments?" />}
            {group.state === 'stopped' && <Action {...actions} label="Ungroup services" change={{ ...base, action: 'ungroup', confirm: group.name }}
              confirm={'Remove the set ' + group.name + '? Services and volumes will remain. Future deployments will run independently.'} />}
          </>}
        </BumbleCDStack></BumbleCDCard>
      </Section>;
    })}
    <Section title="Create a stateful set" hint="Each replica gets its own private name and retained disk. Database replication requires a separate cluster setup.">
      <BumbleCDCard><Action {...actions} change={{ action: 'create' }} label="Create and deploy" confirm="Provision one disk per replica and deploy in order?">
        <FormFieldGrid>
          <Select name="scope" label="Environment" description="Choose a private environment network." options={data.environments} initial={scope} />
          <BumbleCDTextInput name="name" required label="Set name" placeholder="index" description="Names start at index-0, then index-1." maxLength={32} />
          <BumbleCDNumberInput name="replicas" required label="Replicas" description="Start one to 20 independent members." min={1} max={20} allowDecimal={false} defaultValue={1} />
          <Select name="registry" label="Registry" description="Must match the image host." options={data.connections.filter(c => c.kind === 'registry')} />
          <BumbleCDTextInput name="image" required label="Image" placeholder="redis:8-alpine" description="Use a versioned Docker image." />
          <BumbleCDNumberInput name="port" required label="Container port" description="The port used on the private network." min={1} max={65535} allowDecimal={false} defaultValue={8080} />
          <BumbleCDTextInput name="target" label="Mount path" required defaultValue="/data" description="Absolute directory for persistent files." />
          <BumbleCDNativeSelect name="node" label="Placement" description="Each node needs the driver and administrative access."
            data={[{ value: '', label: 'Spread across active nodes' }, ...data.nodes.map(n => ({ value: n.id, label: n.name }))]} />
          <StorageClass data={data} />
        </FormFieldGrid>
        <FormFieldGrid>
          <BumbleCDNumberInput name="cpu_millicores" required min={1} max={64000} allowDecimal={false} defaultValue={500} label="CPU (millicores)" description="Limit for each member." />
          <BumbleCDNumberInput name="memory_mb" required min={16} max={1048576} allowDecimal={false} defaultValue={256} label="Memory (MiB)" description="Limit for each member." />
          <BumbleCDTextInput name="healthcheck" label="Health check" placeholder="redis-cli ping" description="Run this command inside each container." />
        </FormFieldGrid>
        <BumbleCDTextarea name="environment" label="Environment variables" placeholder="LOG_LEVEL=info" autosize minRows={2} description="One KEY=value per line. Each member also receives BUMBLECD_REPLICA_NAME and BUMBLECD_REPLICA_ORDINAL." />
      </Action></BumbleCDCard>
    </Section>
  </>;
}

function Clusters({ data, ...actions }: Props) {
  const names: Record<string, string> = { promote: 'Promote replica', failover: 'Request failover', 'step-down': 'Step down primary', rejoin: 'Rejoin cluster', sync: 'Sync replica' };
  return <>
    {!data.clusters.length && <Section title="Database high availability" hint="Monitor replication and manage existing database clusters.">
      <BumbleCDCard><BumbleCDText>Register a trusted administration client in BUMBLECD_DATABASE_CLUSTERS to inspect Patroni, InnoDB Cluster, Galera, Sentinel, MongoDB or ClickHouse Keeper.</BumbleCDText></BumbleCDCard>
    </Section>}
    {data.clusters.map(cluster => {
      const base = { name: cluster.name, revision: cluster.revision };
      const waiting = ['queued', 'running'].includes(cluster.state);
      return <Section key={cluster.name} title={cluster.name} hint={cluster.engine}>
        <BumbleCDCard><BumbleCDStack gap="md">
          <BumbleCDGroup><StatusBadge state={cluster.state} />
            <BumbleCDText size="sm">{cluster.checked ? 'Last checked ' + new Date(cluster.checked).toLocaleString() : 'No readings yet'}</BumbleCDText>
            {!waiting && <Action {...actions} change={{ ...base, action: 'inspect' }} label="Inspect cluster" />}</BumbleCDGroup>
          {!!cluster.message && <BumbleCDText size="sm">{cluster.message}</BumbleCDText>}
          {cluster.members.map(m => <BumbleCDStack key={m.name} gap="xs">
            <BumbleCDDivider />
            <BumbleCDSimpleGrid cols={{ base: 1, md: 3 }} verticalSpacing="xs">
              <BumbleCDGroup><BumbleCDText fw={600}>{m.name}</BumbleCDText><BumbleCDText size="sm">{m.role}</BumbleCDText></BumbleCDGroup>
              <BumbleCDGroup><StatusBadge state={m.healthy ? 'healthy' : 'unhealthy'} />
                <BumbleCDText size="sm">{[m.status, m.lag].filter(Boolean).join(' · ')}</BumbleCDText>
              </BumbleCDGroup>
              {cluster.fresh && m.action && <Action {...actions} change={{ ...base, target: m.name, action: m.action, confirm: cluster.name }}
                label={names[m.action] ?? m.action} confirm={(names[m.action] ?? m.action) + ' on ' + m.name + ' in ' + cluster.name + '? Traffic may pause.'} />}
            </BumbleCDSimpleGrid>
          </BumbleCDStack>)}
        </BumbleCDStack></BumbleCDCard>
      </Section>;
    })}
  </>;
}

function StorageClass({ data }: { data: Data }) {
  const [driver, setDriver] = useState('');
  const current = data.classes.find(item => item.name === driver);
  return <>
    <BumbleCDNativeSelect name="driver" required label="Driver / storage class" description="Use an installed class on every selected node."
      value={driver} onChange={event => setDriver(event.currentTarget.value)}
      data={[{ value: '', label: 'Select storage' }, ...data.drivers.map(value => {
        const backend = data.classes.find(item => item.name === value)?.backend;
        return { value, label: backend && backend !== value ? value + ' · ' + backend : value };
      })]} />
    {current?.sized && <BumbleCDNumberInput required name="size_gib" label="Capacity (GiB)" min={1} max={999999} allowDecimal={false}
      description="Requested size per volume." />}
  </>;
}

function Volumes({ data, ...actions }: Props) {
  const node = <Select name="node" label="Node" description="Select a ready Swarm node." options={data.nodes} />;
  const name = <BumbleCDTextInput required name="name" placeholder="uploads" label="Volume name" description="Use lowercase letters, numbers and hyphens." />;
  return <>
    <Section title="Create a persistent volume" hint="Volumes created here stay on their node when you remove a service. Stop the service before changing attachments.">
      <BumbleCDCard><Action {...actions} label="Create volume" change={{ action: 'create' }}>
        <FormFieldGrid>{name}{node}
          <StorageClass data={data} />
        </FormFieldGrid>
      </Action></BumbleCDCard>
    </Section>
    {data.volumes.map(v => {
      const base = { id: v.id, generation: v.generation };
      return <Section key={v.id} title={v.name} hint={[data.nodes.find(n => n.id === v.node)?.name ?? v.node,
        v.driver, v.size_gib ? v.size_gib + ' GiB requested' : '', v.usage === null ? 'Usage unknown' : v.usage.toLocaleString() + ' bytes used',
        v.capacity ? v.capacity.toLocaleString() + ' bytes on filesystem' : ''].filter(Boolean).join(' · ')}>
        <BumbleCDCard><BumbleCDStack gap="lg">
          <BumbleCDGroup><StatusBadge state={v.state} />
            {!!v.service && <BumbleCDText size="sm">{data.services.find(s => s.id === v.service)?.name} · {v.target}</BumbleCDText>}
          </BumbleCDGroup>
          {v.state === 'failed' && v.provisioning && <Action {...actions} label="Retry provisioning" change={{ ...base, action: 'retry' }} />}
          {['available', 'failed'].includes(v.state) && !v.provisioning && <>
            <BumbleCDGroup>
              <Action {...actions} label="Measure usage" change={{ ...base, action: 'measure' }} />
              <Action {...actions} label={v.monitor ? 'Stop hourly checks' : 'Check usage hourly'} change={{ ...base, action: v.monitor ? 'unmonitor' : 'monitor' }} />
              {v.measured_at && <BumbleCDText size="sm">Measured {new Date(v.measured_at).toLocaleString()}</BumbleCDText>}
              {!!v.service && !v.managed && <Action {...actions} label="Detach" change={{ ...base, action: 'detach' }} confirm="Detach this volume and retain its data?" />}
            </BumbleCDGroup>
            <Action {...actions} label="Create snapshot" change={{ ...base, action: 'snapshot' }}>
              <FormFieldGrid><BumbleCDNativeSelect name="destination" label="Snapshot destination" description="Stop the service first. A local copy is always kept."
                data={[{ value: '', label: 'Local only' }, ...data.destinations.map(d => ({ value: String(d.id), label: 'S3 · ' + d.name }))]} /></FormFieldGrid>
            </Action>
            {!!v.size_gib && <Action {...actions} label="Expand volume" change={{ ...base, action: 'expand', node: v.node }}
              confirm="Copy the offline volume to a larger disk and retain the original under the new name?">
              <FormFieldGrid>
                <BumbleCDTextInput name="name" label="Original volume name" required description="Keep the smaller volume as a recovery copy." />
                <BumbleCDNumberInput name="size_gib" required min={v.size_gib + 1} max={999999} allowDecimal={false} label="New capacity (GiB)" description="Must exceed the current request." />
              </FormFieldGrid>
            </Action>}
            {!v.service && <Action {...actions} change={{ ...base, action: 'attach' }} label="Attach volume">
              <FormFieldGrid>{selectService(data)}
                <BumbleCDTextInput required name="target" label="Mount path" description="Absolute directory in the container." placeholder="/data" />
              </FormFieldGrid>
            </Action>}
            {!!v.archives.length && ['restore', ...(v.service ? ['recover'] : [])].map(action =>
              <Action key={action} {...actions} change={{ ...base, action }} label={action === 'restore' ? 'Restore to new volume' : 'Recover attached volume'}
                confirm={action === 'recover' ? 'Replace the offline attachment with a verified copy and retain the original?' : undefined}>
                <FormFieldGrid>
                  {action === 'restore' ? name : <BumbleCDTextInput required name="name" label="Retain original as" description="Choose a new name for the previous disk." />}
                  {node}<Select name="archive" label="Snapshot" description="Checks the checksum before copying."
                    options={v.archives.map(a => ({ id: a.id, name: [new Date(a.created_at).toLocaleString(), a.size + ' bytes', a.storage_connection__name || 'Local'].join(' · ') }))} />
                </FormFieldGrid>
              </Action>)}
            <Action {...actions} change={{ ...base, action: 'migrate' }} label="Move to node" confirm="Copy the data to the new node and keep the original volume under the specified name?">
              <FormFieldGrid>
                <BumbleCDTextInput required name="name" label="Retained copy name" description="Keep the original data under this name." />
                {node}
              </FormFieldGrid>
            </Action>
          </>}
        </BumbleCDStack></BumbleCDCard>
      </Section>;
    })}
  </>;
}

const example = 'apiVersion: bumblecd.io/v1\nkind: Stack\nmetadata:\n  name: storefront\nservices:\n  web:\n    image: nginx:alpine\n    port: 80\n    replicas: 2';

function Stacks({ data, ...actions }: Props) {
  const targets = [
    { value: 'swarm', label: 'Docker Swarm' }, ...(data.kubernetes ? [{ value: 'kubernetes', label: 'Kubernetes' }] : []),
    ...data.destinations_kube.map(value => ({ value, label: 'Kubernetes · ' + value.split(':')[1] })),
  ];
  const environment = <Select label="Environment" name="scope" description="Destination for the whole Stack." options={data.environments} />;
  const registries = data.connections.filter(c => c.kind === 'registry').map(c => c.name + ' #' + c.id);
  return <>
    <Section title="Plan a Stack" hint="Review changes before deployment. Removing a service from the YAML retains it in BumbleCD.">
      <BumbleCDCard><Action {...actions} label="Generate plan" change={{ action: 'plan' }}>
        <FormFieldGrid>{environment}
          <BumbleCDNativeSelect name="target" label="Target" description="Choose a cluster for the Stack." data={targets} />
        </FormFieldGrid>
        <BumbleCDTextarea name="yaml" required label="bumblecd.yaml" autosize minRows={9} maxRows={24} defaultValue={example} spellCheck={false}
          description={registries.length ? 'Registry IDs · ' + registries.join(', ') : 'Add a container registry before deploying Swarm images.'} />
      </Action></BumbleCDCard>
    </Section>
    {data.stacks.map(s => <Section key={s.id} title={s.name} hint={[data.environments.find(e => e.id === s.scope)?.name, s.target].join(' · ')}>
      <BumbleCDCard><BumbleCDStack gap="md">
        <BumbleCDGroup>
          <StatusBadge state={s.applied ? 'applied' : s.plan ? 'pending' : 'waiting'} />
          <BumbleCDText size="sm" fw={600}>{s.message}</BumbleCDText>
          {s.plan && <BumbleCDText size="sm">Plan #{s.plan}</BumbleCDText>}
        </BumbleCDGroup>
        {s.repository && <BumbleCDText size="sm">{s.repository} · {s.revision.slice(0, 8)} · {s.automatic ? 'Automatic' : 'Approval required'}</BumbleCDText>}
        {s.drift.map(row => <BumbleCDAlert color="yellow" key={row.name} title={row.name + ' differs from the last applied plan'}>
          Changed settings · {row.fields.join(', ')}
        </BumbleCDAlert>)}
        {s.preview.map(row => <BumbleCDGroup key={row.name} justify="space-between">
          <BumbleCDText size="sm" fw={600}>{row.name}</BumbleCDText>
          <BumbleCDStack gap={2} miw={0}>
            <BumbleCDText size="sm">{row.image} · {row.replicas} replicas {row.domains.join(', ')}</BumbleCDText>
            {row.resources.length > 0 && <BumbleCDText size="xs">{row.resources.join(' · ')}</BumbleCDText>}
          </BumbleCDStack>
          <StatusBadge state={row.action} />
        </BumbleCDGroup>)}
        {s.applied && s.target !== 'swarm' && s.preview.map(row =>
          <KubernetesStatus key={s.plan + '-' + row.name} fleet={s.id} service={row.name} csrf={actions.csrf} />)}
        <BumbleCDGroup>
          {s.deployments.map(job => <BumbleCDButton key={job.id} component="a" variant="default"
            href={'/apps/' + job.application_id + '/deployments/' + job.id + '/'}>#{job.id} · {job.state}</BumbleCDButton>)}
          {s.plan && !s.applied && <Action {...actions} label="Apply plan" change={{ action: 'apply', id: s.plan }} confirm="Deploy the services in this plan?" />}
          {s.repository && <Action {...actions} label="Disconnect Git" change={{ action: 'disconnect', id: s.id }} confirm="Stop watching this repository and retain all services?" />}
        </BumbleCDGroup>
        {!s.repository && s.history.some(plan => plan.applied_at) && <Action {...actions} label="Rebuild plan" change={{ action: 'replan' }}
          confirm="Replace the pending plan with this saved configuration for review?">
          <FormFieldGrid>
            <BumbleCDNativeSelect label="Configuration history" name="id" description="Review a previous configuration for this environment."
              data={s.history.filter(plan => plan.applied_at).map(plan => ({
                value: String(plan.id), label: '#' + plan.id + ' · ' + new Date(plan.created_at).toLocaleString(),
              }))} />
          </FormFieldGrid>
        </Action>}
        {s.history.some(plan => plan.applied_at) && <Action {...actions} label="Plan promotion" change={{ action: 'promote' }}
          confirm="Create a reviewable plan in the selected environment? No services will deploy yet.">
          <FormFieldGrid>
            <BumbleCDNativeSelect label="Applied version" name="id" description="Choose a previous image Stack."
              data={s.history.filter(plan => plan.applied_at).map(plan => ({
                value: String(plan.id), label: '#' + plan.id + ' · ' + new Date(plan.created_at).toLocaleString(),
              }))} />
            <Select label="Destination environment" name="scope" description="Review destination-specific settings separately."
              options={data.environments.filter(e => e.id !== s.scope)} />
            <BumbleCDNativeSelect label="Destination cluster" name="target" description="The target stays fixed after planning." data={targets} />
          </FormFieldGrid>
        </Action>}
      </BumbleCDStack></BumbleCDCard>
    </Section>)}
    <Section title="Git sync" hint="BumbleCD checks bumblecd.yaml at the repository root every minute. Only connect trusted repositories.">
      <BumbleCDCard><Action {...actions} label="Connect repository" change={{ action: 'connect' }}>
        <FormFieldGrid>
          {environment}
          <BumbleCDTextInput name="name" placeholder="storefront" label="Stack name" description="Match metadata.name in the manifest." required />
          <Select name="connection" label="Git connection" description="Must match the repository host." options={data.connections.filter(c => c.kind === 'git')} />
          <BumbleCDTextInput name="repository" placeholder="https://github.com/team/infra.git" label="Repository" description="HTTPS URL ending in .git." required />
          <BumbleCDTextInput name="branch" label="Branch" description="Watch this branch for new commits." defaultValue="main" required />
        </FormFieldGrid>
        <BumbleCDCheckbox name="automatic" label="Deploy every valid revision without approval" />
      </Action></BumbleCDCard>
    </Section>
  </>;
}

function Rollouts({ data, ...actions }: Props) {
  return <>
    <Section title="Stage a revision" hint="Save the service configuration first. A healthy candidate starts with no public traffic. Use a small percentage for a canary or promote directly for blue-green.">
      <BumbleCDCard><Action {...actions} label="Stage revision" change={{ action: 'start' }}>
        <FormFieldGrid>{selectService(data)}
          <BumbleCDTextInput name="threshold" type="number" required min={1} max={100} defaultValue="5" label="HTTP error threshold (%)"
            description="Withdraw on 5xx errors after at least 10 requests." />
        </FormFieldGrid>
      </Action></BumbleCDCard>
    </Section>
    {data.rollouts.map(row => <Section key={row.id} title={data.services.find(s => s.id === row.application_id)?.name ?? 'Service'}
      hint={'Stable #' + row.baseline_id + ' · Candidate #' + row.candidate_id}>
      <BumbleCDCard><BumbleCDStack gap="md">
        <BumbleCDGroup><StatusBadge state={row.state} /><BumbleCDText size="sm">{row.message}</BumbleCDText></BumbleCDGroup>
        {row.state === 'ready' && <Action {...actions} label="Shift traffic" change={{ action: 'traffic', id: row.id }}>
          <FormFieldGrid>
            <BumbleCDNativeSelect name="weight" key={row.requested} defaultValue={String(row.requested)} label="Candidate traffic"
              description={'Currently receiving ' + row.weight + '% of requests.'}
              data={[0, 5, 10, 25, 50, 100].map(n => ({ label: n + '%', value: String(n) }))} />
          </FormFieldGrid>
        </Action>}
        {!row.finished && <BumbleCDGroup>
          {row.state === 'ready' && <Action {...actions} label="Promote" change={{ action: 'promote', id: row.id }} confirm="Switch all traffic and deploy this candidate as the stable revision?" />}
          {['ready', 'checking', 'pending'].includes(row.state) && <Action {...actions} label="Withdraw" change={{ action: 'abort', id: row.id }} confirm="Return traffic to the stable revision and remove the candidate?" />}
        </BumbleCDGroup>}
      </BumbleCDStack></BumbleCDCard>
    </Section>)}
  </>;
}

const pages = { settings: Settings, volumes: Volumes, stacks: Stacks, rollouts: Rollouts, stateful: Stateful, clusters: Clusters };

export default function Operations({ bootstrap }: { bootstrap: Bootstrap }) {
  const [params, setParams] = useSearchParams();
  const tab = (Object.keys(tabs) as Tab[]).find(key => key === params.get('tab')) ?? 'settings';
  const Current = tab in pages ? pages[tab as keyof typeof pages] : undefined;
  const { data, loading, error, reload, refreshing } = useResource('operations/', listing);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState({ error: false, text: '' });
  const [pending, setPending] = useState<{ change: Change; confirm: string }>();
  const [reset, setReset] = useState(0);
  const watching = (tab === 'volumes' && data?.volumes.some(v => !['available', 'failed'].includes(v.state)))
    || (tab === 'stateful' && data?.stateful.some(s => s.state === 'applying'))
    || (tab === 'clusters' && data?.clusters.some(c => ['queued', 'running'].includes(c.state)))
    || (tab === 'rollouts' && data?.rollouts.some(row => !row.finished))
    || (tab === 'stacks' && data?.stacks.some(s => s.repository
      || s.deployments.some(job => ['queued', 'running', 'converging'].includes(job.state))));
  useEffect(() => {
    if (!watching || busy || pending || refreshing || error) return;
    const timer = window.setTimeout(reload, 5000);
    return () => window.clearTimeout(timer);
  }, [watching, busy, pending, refreshing, error, reload]);
  async function send(change: Change, confirm?: string) {
    if (confirm) return setPending({ change, confirm });
    setBusy(true);
    setNotice({ error: false, text: '' });
    try {
      const response = await request('operations/', result, undefined, { body: { ...change, section: tab }, csrf: bootstrap.csrf });
      setNotice({ error: false, text: response.message });
      setReset(previous => previous + 1);
      reload();
    } catch (cause) {
      setNotice({ error: true, text: cause instanceof Error ? cause.message : 'Operation failed.' });
    } finally {
      setBusy(false);
      setPending(undefined);
    }
  }
  if (error) return <ErrorState description={errorDescription(error)} onRetry={reload} />;
  if (loading || !data) return <LoadingState />;
  return <BumbleCDStack gap="lg">
    <PageHeader title="Operations" eyebrow={data.ha ? 'High availability' : 'Control plane'}
      actions={<BumbleCDButton variant="default" leftSection={<RefreshCw size={15} />} loading={refreshing}
        onClick={() => { if (!Current) setReset(previous => previous + 1); reload(); }}>Refresh</BumbleCDButton>} />
    <BumbleCDSimpleGrid cols={{ base: 2, sm: 3, lg: 5 }} spacing="xs">
      {(Object.keys(tabs) as Tab[]).filter(key => key !== 'remote' || data.remote_swarms.length).map(key => <BumbleCDButton key={key} px="xs" variant={key === tab ? 'outline' : 'default'}
        aria-pressed={key === tab} disabled={busy} onClick={() => { setParams({ tab: key }); setNotice({ error: false, text: '' }); }}>{tabs[key]}</BumbleCDButton>)}
    </BumbleCDSimpleGrid>
    {notice.text && <BumbleCDAlert color={notice.error ? 'red' : 'green'}>{notice.text}</BumbleCDAlert>}
    {Current ? <Current key={reset} data={data} busy={busy} send={send} csrf={bootstrap.csrf} /> :
      <Reports key={tab + reset} tab={tab} data={data} busy={busy} send={send} csrf={bootstrap.csrf} />}
    {pending && <ConfirmDialog opened title="Confirm operation" description={pending.confirm} confirmLabel="Confirm"
      busy={busy} onClose={() => setPending(undefined)} onConfirm={() => send(pending.change)} />}
  </BumbleCDStack>;
}
