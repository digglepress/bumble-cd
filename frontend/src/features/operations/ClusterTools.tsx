import { useState } from 'react';
import { z } from 'zod';

import { request } from '@/lib/api/client';
import { BumbleCDAlert, BumbleCDButton, BumbleCDCard, BumbleCDGroup, BumbleCDNativeSelect,
  BumbleCDStack, BumbleCDTextarea, BumbleCDTextInput, ConfirmDialog, FormFieldGrid, Section } from '@/ui';

export const targetSchema = z.object({
  target: z.string(), actions: z.string().array(), charts: z.string().array(),
  workloads: z.object({ fleet: z.number(), service: z.string() }).array(),
});
const resultSchema = z.object({ output: z.string(), pods: z.string().array().optional() });
type Target = z.infer<typeof targetSchema>;

export function ClusterTools({ targets, csrf }: { targets: Target[]; csrf: string }) {
  const [index, setIndex] = useState(0);
  const [row, setRow] = useState(0);
  const [pod, setPod] = useState('');
  const [pods, setPods] = useState<string[]>([]);
  const [output, setOutput] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [plan, setPlan] = useState<Record<string, string>>();
  const selected = targets[index] ?? targets[0];
  if (!selected) return null;
  const { target, actions, charts, workloads } = selected;
  const workload = workloads[row];
  function reset() {
    setPod(''); setPods([]); setOutput(''); setError(''); setRow(0);
  }
  async function run(fields: Record<string, string>) {
    setBusy(true); setOutput(''); setError(''); setPlan(undefined);
    try {
      const body = { action: 'kubernetes', target, ...workload, ...fields, confirmed: !!plan };
      const result = await request('cluster/peers/', resultSchema, undefined, { body, csrf });
      setOutput(result.output);
      if (result.pods) {
        setPods(result.pods);
        setPod(result.pods[0] ?? '');
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Cluster unavailable.');
    } finally { setBusy(false); }
  }
  return <Section title="Kubernetes" hint="Inspect applied workloads and manage approved releases.">
    <BumbleCDCard><BumbleCDStack>
      <FormFieldGrid>
        <BumbleCDNativeSelect label="Target" description="Configured cluster and namespace." disabled={busy}
          value={String(index)} data={targets.map((t, i) => ({ label: t.target, value: String(i) }))}
          onChange={e => { reset(); setIndex(Number(e.currentTarget.value)); }} />
        {!!workloads.length && <BumbleCDNativeSelect label="Workload" description="Latest applied revision."
          data={workloads.map((w, i) => ({ label: '#' + w.fleet + ' / ' + w.service, value: String(i) }))}
          value={String(row)} disabled={busy} onChange={e => { reset(); setRow(Number(e.currentTarget.value)); }} />}
        {!!pods.length && <BumbleCDNativeSelect label="Pod" description="Main container." disabled={busy} value={pod}
          data={pods} onChange={e => setPod(e.currentTarget.value)} />}
      </FormFieldGrid>
      {workload && <BumbleCDGroup>
        <BumbleCDButton loading={busy} onClick={() => void run({ operation: 'view' })}>Inspect workload</BumbleCDButton>
        {pod && actions.includes('logs') && <BumbleCDButton disabled={busy} variant="default"
          onClick={() => void run({ operation: 'logs', pod })}>Read logs</BumbleCDButton>}
      </BumbleCDGroup>}
      {pod && actions.includes('terminal') && <form onSubmit={e => {
        e.preventDefault();
        setPlan({ operation: 'terminal', pod, command: String(new FormData(e.currentTarget).get('command')) });
      }}><BumbleCDGroup align="end">
        <BumbleCDTextInput name="command" label="Terminal" description="One shell command in the selected pod. Avoid secrets." required maxLength={2048} />
        <BumbleCDButton type="submit" disabled={busy}>Run command</BumbleCDButton>
      </BumbleCDGroup></form>}
      {['rollback', 'helm'].filter(op => actions.includes(op) && (op === 'helm' ? charts.length : workload)).map(operation =>
        <form key={operation} onSubmit={e => {
          e.preventDefault();
          setPlan({ operation, ...Object.fromEntries(new FormData(e.currentTarget)) } as Record<string, string>);
        }}><BumbleCDGroup align="end">
          {operation === 'helm' && <BumbleCDNativeSelect name="chart" label="Approved chart" data={charts} />}
          <BumbleCDTextInput name="revision" label={operation === 'helm' ? 'Helm revision' : 'Workload revision'}
            description={operation === 'helm' ? 'Leave blank to install or upgrade. Enter a revision to roll back.' : 'Existing rollout revision.'}
            pattern="[1-9][0-9]{0,8}" required={operation === 'rollback'} />
          <BumbleCDButton type="submit" disabled={busy} variant="default">{operation === 'helm' ? 'Apply Helm' : 'Roll back'}</BumbleCDButton>
        </BumbleCDGroup></form>)}
      {error && <BumbleCDAlert color="red">{error}</BumbleCDAlert>}
      {output && <BumbleCDTextarea label="Cluster output" readOnly rows={9} value={output} />}
      {plan && <ConfirmDialog opened title="Confirm cluster change" confirmLabel="Confirm"
        description={[target, plan.chart || plan.pod || workload?.service, plan.operation, plan.revision, plan.command].filter(Boolean).join(' · ')}
        onClose={() => setPlan(undefined)} onConfirm={() => void run(plan)} />}
    </BumbleCDStack></BumbleCDCard>
  </Section>;
}
