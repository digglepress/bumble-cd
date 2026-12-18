import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { z } from 'zod';
import { request } from '@/lib/api/client';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  PageHeader, Section, WaggleAccordion, WaggleAlert, WaggleBadge, WaggleButton, WaggleCheckbox, WaggleGroup,
  WaggleNativeSelect, WaggleNumberInput, WagglePaper, WaggleSimpleGrid, WaggleStack, WaggleText, WaggleTextInput,
} from '@/ui';
import { columns, label, problemText, saved, type Definition, type Details, type Parameter } from './contracts';

export function Members({ people, selected, change }: {
  people: Details['people']; selected: number[]; change: (members: number[]) => void;
}) {
  if (!people) return null;
  return <Section title="Member access" hint="Members also need the corresponding role permissions. Owners always have access.">
    <WaggleSimpleGrid cols={columns}>
      {people.map(p => <WaggleCheckbox label={p.username} key={p.id} checked={selected.includes(p.id)}
        onChange={e => change(e.currentTarget.checked ? [...selected, p.id] : selected.filter(id => id !== p.id))} />)}
    </WaggleSimpleGrid>
  </Section>;
}

function ParameterEditor({ field: f, capture, change, connections, kind }: {
  connections: Details['connections']; kind: string;
  field: Parameter; capture: boolean; change: (patch: Partial<Parameter>) => void;
}) {
  const env = f.key.startsWith('env.');
  const secret = f.type === 'secret';
  const connection = f.key === 'connection' || f.key === 'build_registry';
  const sources = connections.filter(c => c.kind === (f.key === 'connection' ? kind : 'registry'));
  const summary = connection ? sources.find(c => String(c.id) === f.default)?.name : f.default;
  const types = env ? ['text', 'number', 'boolean', 'selection', 'secret']
    : ['number', 'boolean'].includes(f.type) ? [f.type] : ['text', 'selection'];
  const defaults = { label: 'Default value', description: 'Inherited unless overridden.', value: f.default };
  return <WaggleAccordion.Item value={f.key}>
    <WaggleAccordion.Control>
      <WaggleGroup justify="space-between" gap="sm" pr="md">
        <WaggleText span size="sm" fw={600}>{f.name || f.key}</WaggleText>
        <WaggleGroup gap="xs">
          <WaggleText span size="xs" lineClamp={1} maw={220}>{secret ? 'Provided at creation' : f.retain ? 'Use existing value' : summary || 'No default'}</WaggleText>
          <WaggleBadge variant="default" size="sm">{!f.configurable ? 'Locked' : connection ? 'Connection' : f.type}</WaggleBadge>
        </WaggleGroup>
      </WaggleGroup>
    </WaggleAccordion.Control>
    <WaggleAccordion.Panel>
      <WaggleStack gap="md">
        <WaggleSimpleGrid cols={columns}>
          <WaggleTextInput label="Parameter name" description={'Maps to ' + f.key} value={f.name} maxLength={220}
            placeholder="Parameter name" required onChange={e => change({ name: e.currentTarget.value })} />
          <WaggleTextInput label="Description" description="Help shown when configuring a service." placeholder="Describe this setting"
            value={f.description} maxLength={500} onChange={e => change({ description: e.currentTarget.value })} />
          <WaggleNativeSelect label="Value type" description="How this input is validated." value={f.type}
            disabled={types.length === 1} data={types.map(t => ({ value: t, label: connection ? 'Connection' : t[0]!.toUpperCase() + t.slice(1) }))}
            onChange={e => change({ type: e.currentTarget.value, default: '', retain: false, options: [], configurable: true, required: true })} />
          {f.type === 'selection' && <WaggleTextInput label="Options" placeholder="staging,production" description="Separate values with commas."
            value={f.options.join(',')} onChange={e => change({ options: e.currentTarget.value.split(',') })} />}
          {connection && <WaggleNativeSelect {...defaults}
            data={[{ value: '', label: 'No default' }, ...sources.map(c => ({ value: String(c.id), label: c.name + ' · ' + c.host }))]}
            onChange={e => change({ default: e.currentTarget.value })} />}
          {!connection && !secret && !f.retain && (f.type === 'boolean' || f.type === 'selection'
            ? <WaggleNativeSelect {...defaults} data={['', ...(f.type === 'boolean' ? ['true', 'false'] : [...new Set(f.options.map(s => s.trim()).filter(Boolean))])]}
                onChange={e => change({ default: e.currentTarget.value })} />
            : f.type === 'number'
              ? <WaggleNumberInput {...defaults} allowDecimal={false} placeholder="No default" onChange={v => change({ default: String(v) })} />
              : <WaggleTextInput {...defaults} placeholder="No default" onChange={e => change({ default: e.currentTarget.value })} />)}
        </WaggleSimpleGrid>
        <WaggleGroup>
          <WaggleCheckbox label="Allow overrides" disabled={secret} checked={f.configurable} onChange={e => change({ configurable: e.currentTarget.checked })} />
          <WaggleCheckbox label="Required" disabled={secret} checked={f.required} onChange={e => change({ required: e.currentTarget.checked })} />
          {capture && env && !secret && <WaggleCheckbox label="Reuse the original value as a non-secret default"
            checked={!!f.retain} onChange={e => change({ retain: e.currentTarget.checked, default: '' })} />}
        </WaggleGroup>
      </WaggleStack>
    </WaggleAccordion.Panel>
  </WaggleAccordion.Item>;
}

export function Editor({ bootstrap, definition, name: initialName, existing, people, source, onSaved, connections = existing?.connections ?? [] }: {
  connections?: Details['connections'];
  bootstrap: Bootstrap; definition: Definition; name: string; existing?: Details; people?: Details['people']; source?: number; onSaved?: () => void;
}) {
  const navigate = useNavigate();
  const [name, setName] = useState(initialName);
  const [description, setDescription] = useState(existing?.description ?? '');
  const [notes, setNotes] = useState('');
  const [members, setMembers] = useState(existing?.members ?? []);
  const [sections, setSections] = useState(definition.sections);
  const [fields, setFields] = useState(definition.fields);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const cancel = existing ? '/stacks/' + existing.id + '/' : '/apps/' + source + '/';
  async function save() {
    if (!z.string().trim().min(1).max(100).safeParse(name).success) return setError('Enter a stack name.');
    const path = existing ? 'stacks/' + existing.id + '/versions/' : 'services/' + source + '/stacks/';
    setBusy(true);
    setError('');
    try {
      const result = await request(path, saved, undefined, { csrf: bootstrap.csrf, body: {
        name, description, notes, revision: existing?.version, members: people ? members : undefined, sections,
        fields: fields.filter(f => sections.includes(f.section)).map(f => ({ ...f, options: f.options.map(s => s.trim()) })),
      } });
      onSaved?.();
      await navigate('/stacks/' + result.id + '/');
    } catch (e) { setError(problemText(e)); } finally { setBusy(false); }
  }
  return <WaggleStack gap="xl">
    <PageHeader eyebrow={'Stacks / ' + label(definition.kind)} title={existing ? 'Edit Stack' : 'Save as Stack'}
      description="Each version creates independent services. Changes leave existing deployments untouched." />
    <WagglePaper withBorder p="lg">
      <WaggleSimpleGrid cols={columns}>
        <WaggleTextInput label="Stack name" required description="Unique in this Waggle installation." placeholder="django-api" value={name} maxLength={100} onChange={e => setName(e.currentTarget.value)} />
        <WaggleTextInput label="Description" description="Help team members choose this stack." placeholder="API service" value={description} maxLength={500} onChange={e => setDescription(e.currentTarget.value)} />
        <WaggleTextInput label="Version notes" description={'Saved with version ' + ((existing?.version ?? 0) + 1) + '.'} placeholder="What changed?" value={notes} maxLength={500} onChange={e => setNotes(e.currentTarget.value)} />
      </WaggleSimpleGrid>
    </WagglePaper>
    <Section title="Configuration" hint="Choose sections to include. Expand a parameter to change its type, default or override rules.">
      <WagglePaper withBorder p="lg">
        <WaggleStack gap="lg">
          <WaggleSimpleGrid cols={columns}>
            {definition.sections.map(section => <WaggleCheckbox key={section} label={section} disabled={section === 'Service configuration'}
              checked={sections.includes(section)} onChange={e => setSections(e.currentTarget.checked ? [...sections, section] : sections.filter(s => s !== section))} />)}
          </WaggleSimpleGrid>
          <WaggleText size="sm">Only share safe defaults. Variable values are excluded unless explicitly retained. Supply new hostnames for each copy.</WaggleText>
          <WaggleAccordion multiple defaultValue={['Service configuration']}>
            {definition.sections.filter(section => sections.includes(section)).map(section => {
              const items = fields.filter(f => f.section === section);
              return <WaggleAccordion.Item key={section} value={section}>
                <WaggleAccordion.Control fw={600}>{section}</WaggleAccordion.Control>
                <WaggleAccordion.Panel>
                  {section === 'Service configuration' && definition.image && <WaggleText size="sm">{definition.image} · Generated credentials and independent storage</WaggleText>}
                  {section === 'Volumes' ? <WaggleText size="sm">{definition.volumes.map(v => (v.name || v.source || 'Temporary memory') + ' → ' + v.target).join(', ') || 'No extra mounts'}</WaggleText>
                    : section === 'Domains' ? <WaggleText size="sm">{definition.routes.length} route settings. Hostnames are excluded.</WaggleText>
                    : items.length ? <WaggleAccordion multiple>{items.map(f => <ParameterEditor key={f.key} field={f} capture={!existing} connections={connections} kind={definition.kind}
                        change={patch => setFields(prev => prev.map(v => v.key === f.key ? { ...v, ...patch } : v))} />)}</WaggleAccordion>
                    : !definition.image || section !== 'Service configuration' ? <WaggleText size="sm">No settings in this section.</WaggleText> : null}
                </WaggleAccordion.Panel>
              </WaggleAccordion.Item>;
            })}
          </WaggleAccordion>
        </WaggleStack>
      </WagglePaper>
    </Section>
    <Members people={people} selected={members} change={setMembers} />
    {error && <WaggleAlert color="red" role="alert">{error}</WaggleAlert>}
    <WaggleGroup justify="flex-end">
      <WaggleButton component={Link} variant="default" to={cancel}>Cancel</WaggleButton>
      <WaggleButton loading={busy} onClick={save}>{existing ? 'Save new version' : 'Save Stack'}</WaggleButton>
    </WaggleGroup>
  </WaggleStack>;
}
