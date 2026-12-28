import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { create } from 'zustand';
import { z } from 'zod';

import { request, useResource } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  BumbleCDAccordion, BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDCheckbox,
  BumbleCDGroup, BumbleCDModal, BumbleCDNativeSelect, BumbleCDSelect, BumbleCDSimpleGrid,
  BumbleCDStack, BumbleCDText, BumbleCDTextInput, ErrorState, LoadingState, PageHeader, Section,
} from '@/ui';
import { accessNotice, catalog, networkOption, type Overlay } from './NetworkPicker';
import styles from './Networks.module.css';
import { Topology } from './Policies';
import { Traffic } from './Traffic';

type Scope = 'environment' | 'service';
type Kind = Scope | 'cluster';
type Intent = 'create' | 'edit' | 'delete' | 'attach' | 'detach' | 'reconcile';
type Action = { intent: Intent; net?: Overlay; scope?: Scope; target?: number };
type Props = { bootstrap: Bootstrap; kind: Kind };
type Data = z.infer<typeof catalog>;

const titles = {
  create: 'Create network', edit: 'Edit network', delete: 'Delete network',
  attach: 'Attach network', detach: 'Detach network', reconcile: 'Reconcile network',
};
const useFilter = create<{ query: string; search: (query: string) => void }>(set => ({
  query: '', search: query => set({ query }),
}));
const nameSchema = z.string().max(50).regex(/^[a-z0-9]+(-[a-z0-9]+)*$/);
const endpoint = (kind: Scope, id: number) => kind + 's/' + id + '/networks/';

export function sources(net: Overlay, env: number, service?: number) {
  const home = net.owner === env;
  const inherited = net.environments.includes(env);
  const direct = service !== undefined && net.direct.includes(service);
  return { home, inherited, direct, label: home ? 'Default' : inherited && direct ? 'Inherited + direct'
    : direct ? 'Direct' : inherited ? (service ? 'Inherited' : 'Attached') : '' };
}

function NetworkAction({ action, data, csrf, close, reload, allowed }: {
  allowed: Scope[];
  action: Action; data: Data; csrf: string; close: () => void; reload: () => void;
}) {
  const { intent, net } = action;
  const [scope, setScope] = useState<Scope>(action.scope ?? allowed[0] ?? 'environment');
  const [target, setTarget] = useState(action.target);
  const [id, setId] = useState(net?.id);
  const [name, setName] = useState(net?.name ?? '');
  const [description, setDescription] = useState(net?.description ?? '');
  const [subnet, setSubnet] = useState('');
  const [gateway, setGateway] = useState('');
  const [encrypted, setEncrypted] = useState(false);
  const [attachable, setAttachable] = useState(false);
  const [confirm, setConfirm] = useState('');
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const selected = data.networks.find(n => n.id === id);
  const linking = intent === 'attach' || intent === 'detach';
  const editing = intent === 'create' || intent === 'edit';
  const targets = scope === 'environment' ? data.environments : data.services;
  const available = (n: Overlay, pk: number) => scope === 'environment'
    ? n.owner !== pk && !n.environments.includes(pk)
    : n.owner !== data.services.find(s => s.id === pk)?.environment && !n.direct.includes(pk);
  const affected = data.services.filter(s => (scope === 'environment' ? s.environment : s.id) === target);
  const changing = affected.filter(s => scope === 'environment' ? !selected?.direct.includes(s.id)
    : !selected?.environments.includes(s.environment));

  async function submit() {
    if (busy || (linking && (!selected || !target))) return;
    if (editing && !nameSchema.safeParse(name).success) {
      setProblem('Use lowercase letters, numbers and single hyphens, up to 50 characters.');
      return;
    }
    setBusy(true);
    setProblem('');
    const base = 'networks/' + id + '/';
    const url = linking ? endpoint(scope, target!) : intent === 'create' ? 'networks/' : intent === 'reconcile' ? base + 'reconcile/' : base;
    const body = linking ? { network: id, action: intent, confirm: true }
      : intent === 'create' ? { name, description, subnet, gateway, encrypted, attachable, driver: 'overlay' }
      : intent === 'edit' ? { name, description } : { confirm };
    try {
      await request(url, z.object({}), undefined, {
        body, csrf, method: intent === 'delete' ? 'DELETE' : intent === 'edit' ? 'PATCH' : undefined,
      });
      reload();
      close();
    } catch (error) {
      setProblem(error instanceof Error ? error.message : 'Unable to save changes.');
      setBusy(false);
    }
  }

  return <BumbleCDModal opened title={titles[intent]} onClose={() => !busy && close()} size={editing ? 'xl' : 'lg'}>
    <form onSubmit={e => { e.preventDefault(); void submit(); }}>
      <BumbleCDStack>
        {editing && <BumbleCDSimpleGrid cols={{ base: 1, sm: 2, md: 3 }}>
          <BumbleCDTextInput required label="Network name" value={name} maxLength={50} onChange={e => setName(e.currentTarget.value)} />
          <BumbleCDTextInput label="Description" value={description} maxLength={300} onChange={e => setDescription(e.currentTarget.value)} />
          <BumbleCDTextInput label="Driver" value="overlay" readOnly />
          {intent === 'create' && <>
            <BumbleCDTextInput label="IPv4 subnet" placeholder="Automatic" description="Optional, e.g. 10.48.0.0/24" value={subnet} onChange={e => setSubnet(e.currentTarget.value)} />
            <BumbleCDTextInput label="Gateway" placeholder="Automatic" description="An address in this subnet" value={gateway} onChange={e => setGateway(e.currentTarget.value)} />
            <BumbleCDStack gap="sm">
              <BumbleCDCheckbox label="Encrypt overlay traffic" checked={encrypted} onChange={e => setEncrypted(e.currentTarget.checked)} />
              <BumbleCDCheckbox label="Allow standalone containers" checked={attachable} onChange={e => setAttachable(e.currentTarget.checked)} />
            </BumbleCDStack>
          </>}
        </BumbleCDSimpleGrid>}
        {!editing && net && <BumbleCDText fw={600}>{net.name}</BumbleCDText>}
        {linking && <>
          {!net && <BumbleCDSelect searchable label="Network" placeholder="Search networks" value={id ? String(id) : null}
            onChange={v => setId(Number(v))} data={data.networks.filter(n => available(n, target!)).map(networkOption)} />}
          {!action.target && <>
            <BumbleCDNativeSelect label="Attach to" value={scope} data={allowed.map(value => ({ value, label: value === 'service' ? 'Service' : 'Environment' }))}
              onChange={e => { setScope(e.currentTarget.value as Scope); setTarget(undefined); }} />
            <BumbleCDSelect searchable label={scope === 'environment' ? 'Environment' : 'Service'} placeholder="Choose a target"
              value={target ? String(target) : null} onChange={v => setTarget(Number(v))}
              data={targets.filter(t => available(net!, t.id)).map(t => ({ value: String(t.id), label: t.name }))} />
          </>}
          {intent === 'detach' && <BumbleCDText size="sm">Remove the {scope} link{targets.find(t => t.id === target) ? ' for ' + targets.find(t => t.id === target)?.name : ''}.</BumbleCDText>}
          {selected && <BumbleCDText size="sm">On this network · {selected.services.map(s => s.name).join(', ') || 'No services yet'}</BumbleCDText>}
          {target && selected && <>
            <BumbleCDText size="sm">Connectivity changes for {changing.length} of {affected.length} current services{changing.length ? ' · ' + changing.map(s => s.name).join(', ') : ''}</BumbleCDText>
            {changing.length !== affected.length && <BumbleCDText size="sm">Services linked through both scopes keep access until both links are removed.</BumbleCDText>}
            {scope === 'environment' && <BumbleCDText size="sm">Future services {intent === 'attach' ? 'will inherit' : 'will no longer inherit'} this network.</BumbleCDText>}
          </>}
          <BumbleCDAlert color="yellow">{accessNotice} Swarm replaces affected running tasks. Single replicas and databases may be briefly unavailable. Changes take effect after convergence.</BumbleCDAlert>
        </>}
        {intent === 'reconcile' && <BumbleCDText>Check the overlay and retry network changes for its services. Affected tasks may restart.</BumbleCDText>}
        {intent === 'delete' && <BumbleCDTextInput label="Type the network name to confirm deletion" required value={confirm} onChange={e => setConfirm(e.currentTarget.value)} />}
        {problem && <BumbleCDAlert color="red">{problem}</BumbleCDAlert>}
        <BumbleCDGroup justify="flex-end">
          <BumbleCDButton variant="default" type="button" disabled={busy} onClick={close}>Cancel</BumbleCDButton>
          <BumbleCDButton type="submit" color={intent === 'delete' ? 'red' : undefined} loading={busy}
            disabled={linking && (!selected || !target) || intent === 'delete' && confirm !== name}>
            {intent === 'edit' ? 'Save changes' : titles[intent]}
          </BumbleCDButton>
        </BumbleCDGroup>
      </BumbleCDStack>
    </form>
  </BumbleCDModal>;
}

export function NetworkPanel({ bootstrap, kind }: Props) {
  const global = kind === 'cluster';
  const id = bootstrap.id!;
  const { data, loading, error, reload } = useResource(global ? 'networks/' : endpoint(kind, id), catalog);
  const [action, setAction] = useState<Action>();
  const { query, search } = useFilter();
  const can = (p: string) => bootstrap.networkPermissions?.includes(p);
  const allowed = (['environment', 'service'] as const).filter(scope => can('attach_' + scope));
  const pending = data?.services.some(s => ['pending', 'rolling'].includes(s.status));
  useEffect(() => {
    if (pending) {
      const timer = setInterval(reload, 6000);
      return () => clearInterval(timer);
    }
  }, [pending, reload]);
  if (loading) return <LoadingState label="Loading networks" />;
  if (error || !data) return <ErrorState title="Networks unavailable" description={error?.message} onRetry={reload} />;
  if (data.private === false) return <BumbleCDAlert title="Legacy shared network">Stop all services and enable private networking in environment settings before attaching networks.</BumbleCDAlert>;
  const env = data.environment!;
  const service = kind === 'service' ? id : undefined;
  const shown = data.networks.filter(n => global ? (n.name + ' ' + n.description).toLowerCase().includes(query.toLowerCase())
    : sources(n, env, service).label);
  const scoped = (intent: Intent, net?: Overlay) => {
    if (!global) setAction({ intent, net, scope: kind, target: id });
  };
  const controls = <BumbleCDGroup>
    <BumbleCDButton variant="default" onClick={reload}>Refresh</BumbleCDButton>
    {global && can('create') && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'create' })}>Create network</BumbleCDButton>}
    {!global && can('attach_' + kind) && <BumbleCDButton variant="default" onClick={() => scoped('attach')}>Attach network</BumbleCDButton>}
  </BumbleCDGroup>;

  return <BumbleCDStack className={styles.networks}>
    {global ? <PageHeader eyebrow="Platform" title="Networks" description="Private Swarm overlays and the services that share them." actions={controls} />
      : <Section title="Networks" hint={service ? 'Direct connections apply only to this service.' : 'Current and future services inherit these connections.'}>{controls}</Section>}
    {global && <Topology networks={data.networks} csrf={can('policy') ? bootstrap.csrf : undefined} />}
    {service && data.traffic && (can('balance') || can('gateway')) && <Traffic key={service} path={'services/' + service + '/traffic/'} csrf={bootstrap.csrf} />}
    {global && <BumbleCDTextInput aria-label="Filter networks" placeholder="Filter networks" value={query} onChange={e => search(e.currentTarget.value)} />}
    {data.services.filter(s => ['pending', 'rolling', 'failed'].includes(s.status)).map(s =>
      <BumbleCDAlert key={s.id} color={s.status === 'failed' ? 'red' : 'blue'}>{s.name} · Network update {s.status}. {s.status === 'failed' && 'Check Swarm and reconcile the default network.'}</BumbleCDAlert>)}
    {!shown.length && <BumbleCDText>No matching networks.</BumbleCDText>}
    <BumbleCDAccordion variant="separated">
      {shown.map(n => {
        const source = sources(n, env, service);
        const inherited = kind === 'service' && source.inherited;
        return <BumbleCDAccordion.Item value={String(n.id)} key={n.id}>
          <BumbleCDAccordion.Control>
            <BumbleCDGroup justify="space-between" mr="md">
              <BumbleCDText component="span" fw={600}>{n.name}</BumbleCDText>
              <BumbleCDGroup gap="sm">
                <BumbleCDBadge variant="outline">{global ? (n.owner ? 'Environment' : 'Custom') : source.label}</BumbleCDBadge>
                <BumbleCDText component="span" size="sm">{n.driver} · {n.services.length} {n.services.length === 1 ? 'service' : 'services'}</BumbleCDText>
              </BumbleCDGroup>
            </BumbleCDGroup>
          </BumbleCDAccordion.Control>
          <BumbleCDAccordion.Panel>
            <BumbleCDStack>
              {n.description && <BumbleCDText>{n.description}</BumbleCDText>}
              <BumbleCDText size="sm">{n.subnet || 'Automatic subnet'} · {n.gateway || 'Automatic gateway'} · {n.encrypted ? 'Encrypted' : 'Unencrypted'} · {n.attachable ? 'Standalone enabled' : 'Swarm services only'}</BumbleCDText>
              <BumbleCDText size="xs" className={`wg-mono ${styles.identifier}`}>{n.docker_name}</BumbleCDText>
              {n.services.map(s => <BumbleCDGroup key={s.id} justify="space-between">
                <Link to={'/apps/' + s.id + '/networks/'}>{s.name}</Link>
                <BumbleCDText size="sm" className={`wg-mono ${styles.identifier}`}>{n.owner === s.environment && s.alias + ' · '}{s.dns}</BumbleCDText>
                {s.status !== 'default' && <BumbleCDBadge variant="outline" color={s.status === 'failed' ? 'red' : undefined}>{s.status}</BumbleCDBadge>}
                {global && n.direct.includes(s.id) && can('detach_service') &&
                  <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'detach', net: n, scope: 'service', target: s.id })}>Detach service</BumbleCDButton>}
              </BumbleCDGroup>)}
              {n.services.length > 0 && <BumbleCDText size="xs">Use the full service name when short names overlap.</BumbleCDText>}
              {global && data.environments.filter(e => n.environments.includes(e.id)).map(e => <BumbleCDGroup key={e.id} justify="space-between">
                <Link to={'/apps/environments/' + e.id + '/'}>{e.name}</Link>
                {can('detach_environment') && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'detach', net: n, scope: 'environment', target: e.id })}>Detach environment</BumbleCDButton>}
              </BumbleCDGroup>)}
              <BumbleCDGroup>
                {global && (can('attach_environment') || can('attach_service')) && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'attach', net: n })}>Attach network</BumbleCDButton>}
                {global && !n.owner && can('change') && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'edit', net: n })}>Edit network</BumbleCDButton>}
                {global && !n.used && can('delete') && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'delete', net: n })}>Delete network</BumbleCDButton>}
                {inherited && <BumbleCDButton component={Link} to={'/apps/environments/' + env + '/'} variant="default">Manage in environment</BumbleCDButton>}
                {!global && !source.home && (!inherited || source.direct) && can('detach_' + kind) &&
                  <BumbleCDButton variant="default" onClick={() => scoped('detach', n)}>Detach network</BumbleCDButton>}
                {can('reconcile') && (global || source.home) && <BumbleCDButton variant="default" onClick={() => setAction({ intent: 'reconcile', net: n })}>Reconcile network</BumbleCDButton>}
              </BumbleCDGroup>
            </BumbleCDStack>
          </BumbleCDAccordion.Panel>
        </BumbleCDAccordion.Item>;
      })}
    </BumbleCDAccordion>
    {action && <NetworkAction allowed={allowed} action={action} data={data} csrf={bootstrap.csrf} close={() => setAction(undefined)} reload={reload} />}
  </BumbleCDStack>;
}

export default function Networks({ bootstrap }: { bootstrap: Bootstrap }) {
  return <NetworkPanel key={bootstrap.id} bootstrap={bootstrap} kind={bootstrap.screen === 'networks' ? 'cluster' : 'service'} />;
}
