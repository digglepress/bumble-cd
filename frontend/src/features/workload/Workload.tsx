import { useState } from 'react';
import { ArrowRight, Plus, RefreshCw } from 'lucide-react';
import { z } from 'zod';

import { config, createStep, listing, phases, type Config, type Phase, type Step, type WorkloadData } from './contract';
import { errorDescription, request, useResource } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import { useUnsavedChanges } from '@/lib/hooks';
import {
  BumbleCDAlert, BumbleCDButton, BumbleCDCard, BumbleCDCheckbox, BumbleCDGroup, BumbleCDNativeSelect,
  BumbleCDNumberInput, BumbleCDStack, BumbleCDText, BumbleCDTextarea, BumbleCDTextInput, ConsoleView,
  ErrorState, FormActions, FormFieldGrid, LoadingState, PageHeader, Section, StatusBadge,
} from '@/ui';

const logs = z.object({ output: z.string() });
const saved = z.object({ message: z.string() });

function CompanionLogs({ path }: { path: string }) {
  const { data, error, reload } = useResource(path, logs);
  if (error) return <ErrorState description={errorDescription(error)} onRetry={reload} />;
  return data ? <ConsoleView title="Companion logs" label="Container output" size="compact"
    meta="Last 200 lines" content={data.output || 'No output yet.'} /> : <LoadingState />;
}

function StepFields({ step, change, volumes }: {
  step: Step; change: (patch: Partial<Step>) => void; volumes: string[];
}) {
  const companion = step.phase === 'companion';
  return <BumbleCDStack gap="md">
    <FormFieldGrid>
      <BumbleCDTextInput label="Name" description="Unique across this workload." required maxLength={24}
        value={step.name} onChange={e => change({ name: e.currentTarget.value })} />
      <BumbleCDTextInput label="Container image" placeholder="Use the primary image"
        description="Leave blank to reuse the primary image or enter a public image."
        value={step.image} onChange={e => change({ image: e.currentTarget.value, inherit_env: false })} />
      <BumbleCDNumberInput label="Timeout (seconds)" description="Allow 5 to 1,800 seconds for startup or completion."
        allowDecimal={false} value={step.timeout || ''} onChange={n => change({ timeout: Number(n) })} />
      <BumbleCDNumberInput label="CPU (millicores)" description="1,000 millicores equal one CPU."
        allowDecimal={false} value={step.cpu_millicores || ''} onChange={n => change({ cpu_millicores: Number(n) })} />
      <BumbleCDNumberInput label="Memory (MiB)" description="Limit per container. Minimum 8 MiB."
        allowDecimal={false} value={step.memory_mb || ''} onChange={n => change({ memory_mb: Number(n) })} />
      {companion ? <BumbleCDNumberInput label="Replicas" description="One to 20. Shared storage requires one."
        disabled={!!step.shared_volume} allowDecimal={false} value={step.replicas || ''}
        onChange={n => change({ replicas: Number(n) })} /> :
        <BumbleCDNativeSelect label="On failure" description="Applies to timeouts and nonzero exit codes."
          data={[{ value: 'abort', label: 'Abort operation' }, { value: 'continue', label: 'Log warning and continue' }]}
          value={step.failure} onChange={e => change({ failure: e.currentTarget.value === 'abort' ? 'abort' : 'continue' })} />}
      <BumbleCDNativeSelect label="Shared volume" description="Select an attached retained volume to mount at the same path."
        data={[{ value: '', label: 'None' }, ...volumes.map(value => ({ value, label: value }))]}
        value={step.shared_volume} onChange={e => change({ shared_volume: e.currentTarget.value, replicas: 1 })} />
      <BumbleCDCheckbox label="Inherit environment" description="Shares all runtime variables, including secrets. Use only with trusted images."
        checked={step.inherit_env} onChange={e => change({ inherit_env: e.currentTarget.checked })} />
    </FormFieldGrid>
    <BumbleCDTextarea label="Command" required={!companion} autosize minRows={2} maxRows={8}
      description={companion ? 'Use /bin/sh or leave blank for the image default.' : 'Runs once with /bin/sh -c. Reference credentials through environment variables.'}
      value={step.command} onChange={e => change({ command: e.currentTarget.value })} />
  </BumbleCDStack>;
}

function Editor({ data, path, bootstrap, reload }: {
  data: WorkloadData; path: string; bootstrap: Bootstrap; reload: () => void;
}) {
  const [draft, setDraft] = useState<Config>(data.config);
  const [phase, setPhase] = useState<Phase>('companion');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState('');
  const [output, setOutput] = useState('');
  const { steps, dependencies } = draft;
  const dirty = JSON.stringify(draft) !== JSON.stringify(data.config);
  useUnsavedChanges(dirty);
  const available = data.choices.filter(c => !dependencies.some(d => d.service === c.id));
  function change(patch: Partial<Config>) {
    setFailure('');
    setDraft({ ...draft, ...patch });
  }
  function move(index: number, by: number) {
    const next = [...steps];
    const current = next[index];
    const other = next[index + by];
    if (!current || !other || current.phase !== other.phase) return;
    next[index] = other;
    next[index + by] = current;
    change({ steps: next });
  }
  function add() {
    const order = Object.keys(phases);
    const next = [...steps, createStep(phase)].sort((a, b) => order.indexOf(a.phase) - order.indexOf(b.phase));
    change({ steps: next });
  }
  async function save() {
    const result = config.safeParse(draft);
    if (!result.success) {
      const issue = result.error.issues[0];
      setFailure(issue ? issue.path.join(' · ') + ' — ' + issue.message : 'Check the workload fields.');
      return;
    }
    setBusy(true);
    try {
      await request(path, saved, undefined, { csrf: bootstrap.csrf, body: { ...result.data, revision: data.revision } });
      reload();
    } catch (cause) {
      setFailure(cause instanceof Error ? cause.message : 'Could not save the workload.');
    } finally { setBusy(false); }
  }
  return <BumbleCDStack gap="xl">
    <PageHeader title="Workload" eyebrow={data.name}
      description="Set startup conditions, run deployment commands and manage private containers alongside this service."
      actions={<BumbleCDButton variant="default" leftSection={<RefreshCw size={15} />} disabled={dirty} onClick={reload}>Refresh</BumbleCDButton>} />
    {data.pending && <BumbleCDAlert color="yellow">Saved changes are waiting for the next deployment.</BumbleCDAlert>}
    {!data.live && <BumbleCDAlert color="yellow">Swarm could not report companion status.</BumbleCDAlert>}
    {!!data.live?.length && <Section title="Deployed companions" hint="Use these private names from the service’s environment network.">
      <BumbleCDCard><BumbleCDStack gap="sm">
        {data.live.map(item => <BumbleCDGroup key={item.name} justify="space-between">
          <BumbleCDText fw={600}>{item.name}</BumbleCDText>
          <BumbleCDText ff="monospace" size="sm">{item.address}</BumbleCDText>
          <BumbleCDText size="sm">{item.running} / {item.desired} running</BumbleCDText>
          <BumbleCDButton variant="default" onClick={() => setOutput(output === item.name ? '' : item.name)}>
            {output === item.name ? 'Hide logs' : 'View logs'}</BumbleCDButton>
        </BumbleCDGroup>)}
        {output && <CompanionLogs key={output} path={path + output + '/logs/'} />}
      </BumbleCDStack></BumbleCDCard>
    </Section>}
    <Section title="Service dependencies" hint="Wait for services in this environment before starting the workload.">
      <BumbleCDCard><BumbleCDStack gap="md">
        <FormFieldGrid>
          <BumbleCDNativeSelect label="Add dependency" value="" disabled={!available.length || dependencies.length >= 20}
            description="Select a service to add a startup condition."
            data={[{ value: '', label: available.length ? 'Select a service' : 'No more services available' },
              ...available.map(s => ({ label: s.slug, value: String(s.id) }))]}
            onChange={e => change({ dependencies: [...dependencies, { service: Number(e.currentTarget.value), condition: 'healthy' }] })} />
          <BumbleCDNumberInput label="Wait limit (seconds)" description="Stop waiting after 5 to 1,800 seconds."
            value={draft.timeout || ''} allowDecimal={false} onChange={v => change({ timeout: Number(v) })} />
        </FormFieldGrid>
        {dependencies.map((dep, index) => {
          const service = data.choices.find(c => c.id === dep.service);
          return <BumbleCDGroup key={dep.service} gap="sm">
            <BumbleCDText fw={600}>{service?.slug ?? 'Unavailable service'}</BumbleCDText>
            <StatusBadge state={service?.runtime__state ?? 'unknown'} />
            <BumbleCDNativeSelect aria-label={'Condition for ' + service?.slug} data={[
              { label: 'All replicas healthy', value: 'healthy' }, { label: 'A replica running', value: 'running' },
            ]} value={dep.condition} onChange={e => change({ dependencies: dependencies.map((d,i) => i === index
              ? { ...d, condition: e.currentTarget.value === 'running' ? 'running' : 'healthy' } : d) })} />
            <ArrowRight size={15} /><BumbleCDText>{data.name}</BumbleCDText>
            <BumbleCDButton variant="subtle" color="red" onClick={() => change({ dependencies: dependencies.filter(d => d !== dep) })}>Remove</BumbleCDButton>
          </BumbleCDGroup>;
        })}
      </BumbleCDStack></BumbleCDCard>
    </Section>
    <Section title="Containers and hooks" hint="Init → pre-deploy → companions → primary → post-deploy. Stop and rollback hooks run on their own operations.">
      <BumbleCDStack gap="md">
        <BumbleCDGroup>
          <BumbleCDNativeSelect aria-label="Step type" value={phase} data={Object.entries(phases).map(([value,label]) => ({ value,label }))}
            onChange={e => setPhase(e.currentTarget.value as Phase)} />
          <BumbleCDButton onClick={add} leftSection={<Plus size={15} />} disabled={steps.length >= 16}>Add step</BumbleCDButton>
        </BumbleCDGroup>
        {steps.map((step, index) => <BumbleCDCard key={index}>
          <BumbleCDStack gap="md">
            <BumbleCDGroup justify="space-between">
              <BumbleCDText fw={600}>{phases[step.phase]} · {index + 1}</BumbleCDText>
              <BumbleCDGroup gap="xs">
                {steps[index - 1]?.phase === step.phase && <BumbleCDButton variant="default" onClick={() => move(index,-1)}>Move up</BumbleCDButton>}
                {steps[index + 1]?.phase === step.phase && <BumbleCDButton variant="default" onClick={() => move(index,1)}>Move down</BumbleCDButton>}
                <BumbleCDButton variant="subtle" color="red" onClick={() => change({ steps: steps.filter((_,i) => i !== index) })}>Remove step</BumbleCDButton>
              </BumbleCDGroup>
            </BumbleCDGroup>
            <StepFields step={step} volumes={data.volumes} change={patch => change({
              steps: steps.map((s,i) => index === i ? { ...s, ...patch } : s),
            })} />
          </BumbleCDStack>
        </BumbleCDCard>)}
      </BumbleCDStack>
    </Section>
    {failure && <BumbleCDAlert color="red">{failure}</BumbleCDAlert>}
    <FormActions hint="Saving does not restart the service. Deploy when ready.">
      <BumbleCDButton variant="default" disabled={!dirty || busy} onClick={() => { change(data.config); reload(); }}>Discard changes</BumbleCDButton>
      <BumbleCDButton disabled={!dirty} loading={busy} onClick={save}>Save workload</BumbleCDButton>
    </FormActions>
  </BumbleCDStack>;
}

export default function Workload({ bootstrap }: { bootstrap: Bootstrap }) {
  const path = 'services/' + bootstrap.id + '/workload/';
  const { data, loading, error, reload } = useResource(path, listing);
  if (error) return <ErrorState description={errorDescription(error)} onRetry={reload} />;
  if (!data || loading) return <LoadingState />;
  return <Editor key={data.revision} data={data} path={path} bootstrap={bootstrap} reload={reload} />;
}
