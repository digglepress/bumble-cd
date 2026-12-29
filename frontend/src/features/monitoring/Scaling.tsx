import { useState } from 'react';
import { ReplicaInput } from './ReplicaInput';
import { Link } from 'react-router-dom';
import { z } from 'zod';

import { Events, eventsSchema, useRuntimeRefresh } from '@/features/services/Runtime';
import { errorDescription, request, useResource } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import { useUnsavedChanges } from '@/lib/hooks';
import {
  ErrorState, FormFieldGrid, LoadingState, PageHeader, Section, StatusBand, BumbleCDAlert, BumbleCDButton,
  BumbleCDCard, BumbleCDGroup, BumbleCDNativeSelect, BumbleCDNumberInput, BumbleCDStack, BumbleCDText, BumbleCDTextInput,
} from '@/ui';
import { format, point } from './Monitoring';

const count = z.number().int().min(1).max(100);
const minimumCount = z.number().int().min(0).max(100);
const metrics = [
  { value: '', label: 'No event metric' }, { value: 'requests', label: 'HTTP requests per second' },
  { value: 'latency', label: 'HTTP response time (ms)' }, { value: 'redis', label: 'Redis queue depth' },
  { value: 'rabbitmq', label: 'RabbitMQ messages' }, { value: 'connections', label: 'Database connections' },
  { value: 'custom', label: 'Custom gauge' },
];
const automatic = z.object({
  automatic: z.literal(true), revision: z.number(), minimum: minimumCount, maximum: count,
  metric: z.string().default(''), target: z.number().int().min(1).max(1e9).default(100),
  schedule: z.string().regex(/^$|^(?:[01]\d|2[0-3]):[0-5]\d-(?:[01]\d|2[0-3]):[0-5]\d$/).default(''),
  scheduled: count.default(1),
  cpu: count.nullable(), memory: count.nullable(), interval: z.number().int().min(30).max(600),
  stabilization: z.number().int().min(60).max(1800), step: z.number().int().min(1).max(10),
});
const scaling = z.object({
  name: z.string(), can_manage: z.boolean(), blocked: z.string(), status: z.string(),
  revision: z.number(), replicas: minimumCount, memory_limit: z.number().nullable(), cpu_limit: z.number().nullable(),
  policy: z.union([automatic.omit({ revision: true }), z.strictObject({})]),
  current: point.nullable(), events: eventsSchema,
});

const manual = z.object({ automatic: z.literal(false), revision: z.number(), replicas: count });
const validate = z.discriminatedUnion('automatic', [manual, automatic])
  .refine(v => !v.automatic || v.minimum <= v.maximum, 'Minimum replicas cannot exceed maximum replicas.')
  .refine(v => !v.automatic || v.cpu || v.memory || v.metric || v.schedule, 'Set a resource target, event metric or schedule.')
  .refine(v => !v.automatic || v.minimum || (!v.cpu && !v.memory && !['requests', 'latency'].includes(v.metric)),
    'To sleep at zero replicas, clear CPU, memory and HTTP targets. Use a schedule or an external gauge.');

function initial(data: z.infer<typeof scaling>) {
  return {
    revision: data.revision, replicas: data.replicas || 1, automatic: false, minimum: 1,
    metric: '', target: 100, schedule: '', scheduled: 1,
    maximum: Math.max(5, data.replicas), interval: 30, stabilization: 300, step: 2,
    cpu: data.cpu_limit ? 70 : null, memory: data.memory_limit ? 80 : null, ...data.policy,
  };
}

type Draft = ReturnType<typeof initial>;
type Setting = Exclude<keyof Draft, 'revision' | 'automatic' | 'metric' | 'schedule'>;

function Editor({ data, path, csrf, reload }: {
  data: z.infer<typeof scaling>; path: string; csrf: string; reload: () => void;
}) {
  const [draft, setDraft] = useState<Draft>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const values = draft ?? initial(data);
  const changed = draft && draft.revision !== data.revision;
  useUnsavedChanges(!!draft);
  function edit(change: Partial<Draft>) {
    setDraft({ ...values, ...change });
    setMessage('');
    setError('');
  }
  async function save() {
    const result = validate.safeParse(values);
    if (!result.success) {
      const issue = result.error.issues[0];
      setError(issue?.path.length ? 'Check ' + String(issue.path[0]) + '. ' + issue.message : issue?.message ?? 'Check your settings.');
      return;
    }
    setSaving(true);
    setMessage('');
    setError('');
    try {
      const saved = await request(path, z.object({ message: z.string() }), undefined, { body: result.data, csrf });
      setMessage(saved.message);
      setDraft(undefined);
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Scaling settings could not be saved.');
    } finally { setSaving(false); }
  }
  function number(key: Setting, label: string, description: string, min = 1, max = 100) {
    if (key === 'minimum' || key === 'maximum' || key === 'scheduled' || key === 'step' || key === 'replicas') {
      return <ReplicaInput label={label} description={description} disabled={saving} min={min} max={max}
        value={values[key]} onChange={value => edit({ [key]: typeof value === 'number' ? value : null })} />;
    }
    const optional = key === 'cpu' || key === 'memory';
    const unavailable = key === 'cpu' && !data.cpu_limit || key === 'memory' && !data.memory_limit;
    return (
      <BumbleCDNumberInput label={label} description={unavailable ? 'Deploy a limit to enable this target.' : description}
        placeholder={optional ? 'Off' : String(min)} min={min} max={max} value={values[key] ?? ''}
        allowDecimal={false} hideControls required={!optional} disabled={unavailable || saving}
        onChange={value => edit({ [key]: typeof value === 'number' ? value : null })} />
    );
  }
  return (
    <Section title="Scaling policy" hint="Only the running service changes. The saved deployment configuration stays intact.">
      <BumbleCDCard>
        {data.blocked ? <BumbleCDText size="sm">{data.blocked}</BumbleCDText> :
          !data.can_manage ? <BumbleCDText size="sm">Ask an owner for permission to manage scaling.</BumbleCDText> :
            <form noValidate onSubmit={e => { e.preventDefault(); void save(); }}>
              <BumbleCDStack gap="lg">
                <FormFieldGrid>
                  <BumbleCDNativeSelect label="Mode" description="Choose who sets the replica count." required
                    value={values.automatic ? 'automatic' : 'manual'} disabled={saving}
                    data={[{ value: 'manual', label: 'Manual' }, { value: 'automatic', label: 'Automatic' }]}
                    onChange={e => edit({ automatic: e.currentTarget.value === 'automatic' })} />
                  {values.automatic ? <>
                    {number('minimum', 'Minimum replicas', 'Use zero for scheduled or external wake-up.', 0)}
                    {number('maximum', 'Maximum replicas', 'Upper bound, subject to quotas.')}
                  </> : number('replicas', 'Replicas', 'Keep this count until the next deployment.')}
                </FormFieldGrid>
                {values.automatic && <>
                  <Section title="Resource targets" hint="Clear a target to turn it off. The highest demand wins.">
                    <FormFieldGrid>
                      {number('cpu', 'CPU target (%)', 'Average share of the per-replica CPU limit.')}
                      {number('memory', 'Memory target (%)', 'Average share of the per-replica memory limit.')}
                      <BumbleCDNativeSelect label="Event metric" description="HTTP uses edge readings. Other gauges need a collector."
                        data={metrics} value={values.metric} disabled={saving} onChange={e => edit({ metric: e.currentTarget.value })} />
                    </FormFieldGrid>
                  </Section>
                  <Section title="Events and schedule" hint="An external collector must report at least every 75 seconds. Sleeping services wake on a schedule or external demand.">
                    <FormFieldGrid>
                      {values.metric && number('target', 'Event target', values.metric === 'latency' ? 'Mean response time in milliseconds.' : 'Units of demand per replica.', 1, 1e9)}
                      <BumbleCDTextInput label="Daily window (UTC)" description="Use HH:MM-HH:MM. Leave blank to disable."
                        placeholder="08:00-18:00" value={values.schedule} disabled={saving} onChange={e => edit({ schedule: e.currentTarget.value })} />
                      {values.schedule && number('scheduled', 'Scheduled minimum', 'Minimum replicas during this window.')}
                    </FormFieldGrid>
                  </Section>
                  <Section title="Scaling speed" hint="BumbleCD waits for a complete set of fresh readings before acting.">
                    <FormFieldGrid>
                      {number('interval', 'Change interval (seconds)', 'Wait 30–600 seconds between changes.', 30, 600)}
                      {number('step', 'Maximum increase', 'Add up to 10 replicas per change.', 1, 10)}
                      {number('stabilization', 'Scale-down window (seconds)', 'Wait 60–1,800 seconds before removing one.', 60, 1800)}
                    </FormFieldGrid>
                  </Section>
                </>}
                {changed && <BumbleCDAlert color="yellow">The service changed while you were editing. Discard changes to load the latest settings.</BumbleCDAlert>}
                {error && <BumbleCDAlert color="red" role="alert">{error}</BumbleCDAlert>}
                {message && <BumbleCDText size="sm" role="status">{message}</BumbleCDText>}
                <BumbleCDGroup>
                  {draft && <BumbleCDButton type="button" variant="default" disabled={saving}
                    onClick={() => { setDraft(undefined); setError(''); reload(); }}>Discard changes</BumbleCDButton>}
                  <BumbleCDButton type="submit" loading={saving}>Save scaling policy</BumbleCDButton>
                </BumbleCDGroup>
              </BumbleCDStack>
            </form>}
      </BumbleCDCard>
    </Section>
  );
}

export default function Scaling({ bootstrap }: { bootstrap: Bootstrap }) {
  const path = 'services/' + bootstrap.id + '/scaling/';
  const { data, error, loading, refreshing, reload } = useResource(path, scaling);
  useRuntimeRefresh(!!data && !refreshing, reload);
  return (
    <BumbleCDStack gap="xl">
      <PageHeader title="Scaling" eyebrow={data?.name ?? 'Service'}
        description="Manage replicas for this service."
        actions={<BumbleCDButton component={Link} to={'/apps/' + bootstrap.id + '/monitoring/'} variant="default">View monitoring</BumbleCDButton>} />
      {error && <ErrorState description={errorDescription(error)} onRetry={reload} />}
      {loading && <LoadingState />}
      {data && <>
        <StatusBand items={[
          { label: 'Current mode', value: 'automatic' in data.policy ? 'Automatic' : 'Manual' },
          { label: 'Replicas', value: (data.current?.running ?? '—') + ' / ' + data.replicas, hint: 'Running / target' },
          { label: 'CPU limit', value: format(data.cpu_limit, ' m'), hint: 'Per replica' },
          { label: 'Memory limit', value: format(data.memory_limit, ' MiB'), hint: 'Per replica' },
        ]} />
        {data.status && !data.blocked && <BumbleCDText size="sm">{data.status}</BumbleCDText>}
        <Editor key={path} data={data} path={path} csrf={bootstrap.csrf} reload={reload} />
        <Events title="Scaling history" events={data.events} />
      </>}
    </BumbleCDStack>
  );
}
