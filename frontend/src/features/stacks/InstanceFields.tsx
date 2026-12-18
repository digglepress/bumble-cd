import { useState } from 'react';
import { GitSourceSelect, useGitSource } from '@/features/management/GitSourceSelect';
import {
  WaggleAccordion, WaggleAlert, WaggleButton, WaggleCheckbox, WaggleGroup, WaggleNativeSelect,
  WaggleNumberInput, WagglePaper, WagglePasswordInput, WaggleSimpleGrid, WaggleStack, WaggleText,
  WaggleTextInput, WaggleTitle,
} from '@/ui';
import { columns, type Definition, type Options, type Parameter, type Row } from './contracts';

type Props = {
  row: Row; options: Options; definition: Definition; update: (patch: Partial<Row>) => void;
};

function ParameterInput({ field, value, change, options, git, managedGit, kind }: {
  field: Parameter; value: string; change: (value: string) => void; options: Options; git: ReturnType<typeof useGitSource>;
  managedGit: boolean; kind: string;
}) {
  const { name, type, configurable, required, key } = field;
  const description = field.description || (type === 'secret' ? 'Required for this service only.' : configurable ? 'Inherited unless changed.' : 'Locked by the stack.');
  const props = { value, label: name, description, disabled: !configurable, required };
  const textChange = (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => change(e.currentTarget.value);
  if (key === 'connection' || key === 'build_registry') {
    const entries = options.connections.filter(c => c.kind === (key === 'connection' ? kind : 'registry'));
    return <WaggleNativeSelect {...props} onChange={textChange} data={[
      { value: '', label: required ? 'Select a connection' : 'Default registry' },
      ...entries.map(c => ({ value: String(c.id), label: c.name + ' · ' + c.host })),
    ]} />;
  }
  if (managedGit && (key === 'repository' || key === 'git_branch')) {
    return <GitSourceSelect field={{ name: key, label: name, disabled: !configurable, errors: [] }}
      source={key === 'repository' ? git.repositories : git.branches} value={value} onChange={change} />;
  }
  if (key === 'submodule_connections') {
    return <WaggleCheckbox.Group label={name} description={description} value={value.split(',').filter(Boolean)}
      onChange={ids => change(ids.join(','))}>
      <WaggleStack gap="xs" mt="xs">{options.connections.filter(c => c.kind === 'git').map(c =>
        <WaggleCheckbox key={c.id} label={c.name} disabled={!configurable} value={String(c.id)} />)}</WaggleStack>
    </WaggleCheckbox.Group>;
  }
  if (type === 'secret') return <WagglePasswordInput {...props} autoComplete="new-password" placeholder="Enter a new value" onChange={e => change(e.currentTarget.value)} />;
  if (type === 'number') return <WaggleNumberInput {...props} allowDecimal={false} placeholder="No default" onChange={v => change(String(v))} />;
  if (type === 'selection' || type === 'boolean') return <WaggleNativeSelect {...props}
    data={['', ...(type === 'selection' ? field.options : ['true', 'false'])]} onChange={textChange} />;
  return <WaggleTextInput {...props} placeholder={name} onChange={textChange} />;
}

function Routes({ row, update }: Pick<Props, 'row' | 'update'>) {
  function patch(index: number, values: Partial<Row['domains'][number]>) {
    update({ domains: row.domains.map((item, i) => i === index ? { ...item, ...values } : item) });
  }
  return <WaggleStack gap="md">
    {row.domains.map((route, i) => <WaggleStack key={i} gap="xs">
      <WaggleSimpleGrid cols={columns}>
        <WaggleTextInput label="Hostname" description="Use an unassigned hostname." placeholder="api.example.com" required
          value={route.hostname} onChange={e => patch(i, { hostname: e.currentTarget.value })} />
        <WaggleNumberInput label="Target port" description="Defaults to the service port." placeholder="Service port" min={1} max={65535}
          value={route.target_port ?? ''} onChange={v => patch(i, { target_port: v === '' ? null : Number(v) })} />
        <WaggleTextInput label="Path prefix" description="Leave blank to route all paths." placeholder="/api"
          value={route.path_prefix} onChange={e => patch(i, { path_prefix: e.currentTarget.value })} />
      </WaggleSimpleGrid>
      <WaggleGroup justify="flex-end"><WaggleButton variant="default" size="xs" onClick={() => update({ domains: row.domains.filter((_, j) => i !== j) })}>Remove domain</WaggleButton></WaggleGroup>
    </WaggleStack>)}
    <WaggleGroup><WaggleButton variant="default" onClick={() => update({ domains: [...row.domains, { hostname: '', target_port: null, path_prefix: '' }] })}>Add domain</WaggleButton></WaggleGroup>
  </WaggleStack>;
}

export function InstanceFields({ row, options, definition, update, index, duplicate, remove }: Props & {
  index: number; duplicate?: () => void; remove?: () => void;
}) {
  const [opened, setOpened] = useState(() => Array.from(new Set([
    'Service configuration',
    ...definition.fields.filter(f => f.required && !f.default).map(f => f.section),
    ...(row.domains.length ? ['Domains'] : []),
  ])));
  const { fields, kind, volumes } = definition;
  const current = (key: string) => row.values[key] ?? fields.find(f => f.key === key)?.default ?? '';
  const gitId = kind === 'git' && options.connections.some(c => String(c.id) === current('connection') && c.oauth_provider) ? current('connection') : '';
  const git = useGitSource(gitId, current('repository'));
  const projects = new Map(options.environments.map(e => [e.project_id, e.project]));
  const catalog = !['git', 'registry'].includes(kind);
  const dependencies = options.dependencies.filter(d => d.scope_id === row.environment);
  const bindMounts = volumes.filter(v => v.type === 'bind');
  const needsDatabase = definition.dependency_required || !options.databases.includes('sqlite');
  function change(key: string, value: string) {
    const values = { ...row.values };
    const write = (key: string, v: string) => {
      const field = fields.find(f => f.key === key);
      if (!field?.configurable) return;
      if (v === field.default) delete values[key];
      else values[key] = v;
    };
    write(key, value);
    if (kind === 'git' && (key === 'connection' || key === 'repository')) {
      if (key === 'connection') write('repository', '');
      write('git_branch', '');
    }
    update({ values });
  }
  return <WagglePaper withBorder p="lg">
    <WaggleStack gap="md">
      <WaggleGroup justify="space-between">
        <WaggleTitle order={2} size="lg">Service {index + 1}{row.slug && ' · ' + row.slug}</WaggleTitle>
        <WaggleGroup gap="xs">
          {duplicate && <WaggleButton variant="default" size="xs" onClick={duplicate}>Duplicate</WaggleButton>}
          {remove && <WaggleButton variant="default" size="xs" onClick={remove}>Remove</WaggleButton>}
        </WaggleGroup>
      </WaggleGroup>
      <WaggleSimpleGrid cols={columns}>
        <WaggleNativeSelect required label="Project" description="Destination workspace." value={String(row.project || '')}
          data={[{ value: '', label: 'Select a project' }, ...Array.from(projects, ([id, label]) => ({ value: String(id), label }))]}
          onChange={e => update({ project: Number(e.currentTarget.value), environment: 0, dependency: null, password: '', database: '', username: '' })} />
        <WaggleNativeSelect required label="Environment" description="Choose the deployment target." value={String(row.environment || '')} disabled={!row.project}
          data={[{ value: '', label: 'Select an environment' }, ...options.environments.filter(e => e.project_id === row.project).map(e => ({ value: String(e.id), label: e.name }))]}
          onChange={e => update({ environment: Number(e.currentTarget.value), dependency: null, password: '', database: '', username: '' })} />
        <WaggleTextInput required label="Service name" description="Unique within this environment." placeholder="api-staging" value={row.slug} maxLength={40}
          onChange={e => update({ slug: e.currentTarget.value })} />
        {catalog && <WaggleNativeSelect required label="Storage node" description="Hosts the new data volume." value={row.node}
          data={[{ value: '', label: 'Select a node' }, ...options.nodes.map(n => ({ value: n.id, label: n.name }))]}
          onChange={e => update({ node: e.currentTarget.value })} />}
        {options.databases.length > 0 && <WaggleNativeSelect label="Database dependency" required={needsDatabase}
          description="Compatible databases in this environment." value={String(row.dependency || '')}
          data={[{ value: '', label: needsDatabase ? 'Select an existing database' : 'Embedded SQLite' },
            ...dependencies.map(d => ({ value: String(d.id), label: d.slug + ' · ' + d.database_engine }))]}
          onChange={e => update({ dependency: Number(e.currentTarget.value) || null, database: '', username: '', password: '' })} />}
        {(row.dependency || options.database) && <>
          <WaggleTextInput label="Database name" required={!!row.dependency} description={row.dependency ? 'Existing logical database.' : 'Used by engines with an initial database.'}
            placeholder="waggle" value={row.database} onChange={e => update({ database: e.currentTarget.value })} />
          <WaggleTextInput label="Username" required={!!row.dependency} description={row.dependency ? 'Dedicated database user.' : 'Used by engines with an initial user.'}
            placeholder="waggle" value={row.username} onChange={e => update({ username: e.currentTarget.value })} />
        </>}
        {!!row.dependency && <WagglePasswordInput label="Database password" required autoComplete="new-password" description="Credentials for this database only."
          placeholder="Database password" value={row.password} onChange={e => update({ password: e.currentTarget.value })} />}
      </WaggleSimpleGrid>
      {catalog && <WaggleText size="sm">{definition.image} · A new data volume and fresh managed credentials will be created.</WaggleText>}
      {bindMounts.length > 0 && <WaggleAlert color="yellow" title="Host bind mounts">
        <WaggleCheckbox label={'Allow access to ' + bindMounts.map(m => m.source).join(', ')}
          checked={row.confirm_binds} onChange={e => update({ confirm_binds: e.currentTarget.checked })} />
      </WaggleAlert>}
      <WaggleAccordion multiple value={opened} onChange={setOpened}>
        {definition.sections.map(section => {
          const group = fields.filter(f => f.section === section);
          if (!group.length && !(section === 'Domains' && !options.database) && !(section === 'Volumes' && volumes.length)) return null;
          return <WaggleAccordion.Item key={section} value={section}>
            <WaggleAccordion.Control fw={600}>{section}</WaggleAccordion.Control>
            <WaggleAccordion.Panel>
              {section === 'Domains' ? <Routes row={row} update={update} />
                : section === 'Volumes' ? volumes.map(v => <WaggleText size="sm" key={v.target}>{v.name || v.source || 'Temporary memory'} → {v.target}</WaggleText>)
                : <WaggleSimpleGrid cols={columns}>{group.map(f => <ParameterInput key={f.key} field={f} kind={kind} managedGit={!!gitId}
                    value={current(f.key)} change={v => change(f.key, v)} options={options} git={git} />)}</WaggleSimpleGrid>}
            </WaggleAccordion.Panel>
          </WaggleAccordion.Item>;
        })}
      </WaggleAccordion>
    </WaggleStack>
  </WagglePaper>;
}
