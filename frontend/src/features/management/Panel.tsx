import { useCallback, useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Check, Copy, Pencil, Plus, SearchX, Trash2 } from 'lucide-react';
import { z } from 'zod';

import type { Bootstrap } from '@/lib/api/contracts';
import { useUnsavedChanges } from '@/lib/hooks';
import {
  ConfirmDialog, EmptyState, ErrorState, FilterChips, FormActions, FormSection, LoadingState,
  MissingState, PageHeader, PaginationControls, ResourceRow, SearchField, Section, StatusBadge,
  StickyActionBar, UnavailableState, WaggleAlert, WaggleBox, WaggleButton, WaggleCard, WaggleCheckbox,
  WaggleGroup, WaggleModal, WaggleNativeSelect, WagglePasswordInput, WaggleSimpleGrid, WaggleStack, WaggleText, WaggleTextarea,
  WaggleTextInput,
} from '@/ui';

const inputValue = z.union([z.string(), z.array(z.string()), z.boolean()]);
const choice = z.object({ value: z.string(), label: z.string() });
const field = z.object({
  name: z.string(),
  label: z.string(),
  kind: z.enum(['text', 'textarea', 'password', 'checkbox', 'number', 'select', 'multiple']),
  value: inputValue,
  choices: z.array(choice),
  required: z.boolean(),
  disabled: z.boolean(),
  help: z.string(),
  errors: z.array(z.string()),
});
const action = z.object({
  label: z.string(),
  fields: z.record(z.string(), z.string()),
  endpoint: z.string().optional(),
});
const teamPermission = z.object({ codename: z.string(), label: z.string(), description: z.string(), group: z.string() });
const teamRole = z.object({
  id: z.number(), name: z.string(), slug: z.string(), description: z.string(),
  permissions: z.array(z.string()), system: z.boolean(), members: z.number().optional(),
});
const teamMember = z.object({
  id: z.number(), username: z.string(), email: z.string(), active: z.boolean(), staff: z.boolean(),
  owner: z.boolean(), role_id: z.number().nullable(), role_name: z.string(),
  overrides: z.record(z.string(), z.boolean()), effective: z.array(z.string()),
});
const teamSchema = z.object({ permissions: z.array(teamPermission), roles: z.array(teamRole), members: z.array(teamMember) });
const panelSchema = z.object({
  title: z.string(),
  sections: z.array(z.object({
    fields: z.array(field),
    groups: z.array(z.object({ title: z.string(), names: z.array(z.string()) })).optional(),
    errors: z.array(z.string()),
    submit: z.string(),
    fixed: z.record(z.string(), z.string()),
  })),
  rows: z.array(z.object({
    title: z.string(),
    detail: z.string().optional(),
    href: z.string().optional(),
    actions: z.array(action).optional(),
  })),
  links: z.array(z.object({ label: z.string(), href: z.string() })),
  note: z.string().nullish(),
  secret: z.string().optional(),
  action: action.nullish(),
  secondary_action: action.nullish(),
  delete_domain: z.boolean().optional(),
  page: z.number().optional(),
  pages: z.number().optional(),
  git_accounts: z.array(z.number()).optional(),
  mount_fields: z.array(field).optional(),
  mounts: z.array(z.array(field)).optional(),
  team: teamSchema.optional(),
});
type Panel = z.infer<typeof panelSchema>;
type Field = z.infer<typeof field>;
type Values = Record<string, string | string[]>;

const redirect = z.object({ url: z.string().startsWith('/').refine((value) => !value.startsWith('//')) });
const picker = z.object({ items: z.array(z.unknown()), next: z.string() });
const repository = z.object({ url: z.string(), name: z.string(), default_branch: z.string().optional() });

const MONO_FIELD_NAMES = new Set([
  'variables', 'inline_env', 'private_key', 'public_key', 'image',
  'hostname', 'path_prefix', 'healthcheck', 'command', 'labels', 'domain',
]);

// Mantine controls with no text-input label still need to reserve the same
// label/description space as their neighbouring fields in the three-column
// service form. Keeping these values with the branded layout primitives makes
// the alignment intentional without introducing page-specific CSS selectors.
const CHECKBOX_FIELD_OFFSET = 39;
const MULTIPLE_FIELD_OFFSET = 14;

function ServiceFieldGrid({ children }: { children: ReactNode }) {
  return (
    <WaggleSimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="md" verticalSpacing="md">
      {children}
    </WaggleSimpleGrid>
  );
}

type NewVariable = {
  name: string;
  value: string;
  value_type: 'single' | 'multiline';
  interpolation: 'literal' | 'interpolate';
  buildtime: boolean;
  runtime: boolean;
};

const emptyNewVariable: NewVariable = {
  name: '', value: '', value_type: 'single', interpolation: 'interpolate', buildtime: true, runtime: true,
};

function parseNewVariables(text: string): NewVariable[] {
  return text.split(/\r?\n/).map((line) => line.trim()).filter((line) => line && !line.startsWith('#'))
    .map((line) => {
      const separator = line.indexOf('=');
      if (separator < 1) return undefined;
      const name = line.slice(0, separator).trim();
      let value = line.slice(separator + 1).trim();
      if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) value = value.slice(1, -1);
      return { ...emptyNewVariable, name, value };
    }).filter((item): item is NewVariable => item !== undefined && /^[A-Za-z_][A-Za-z0-9_]*$/.test(item.name));
}

function formatNewVariables(items: NewVariable[]) {
  return items.map((item) => `${item.name}=${/^[^\s#'"\\]*$/.test(item.value) ? item.value : JSON.stringify(item.value)}`).join('\n');
}

function panelEyebrow(base: string) {
  if (base.includes('audit')) return 'Operate / Audit';
  if (base.includes('team')) return 'Admin / Access';
  if (base.includes('upgrade')) return 'Admin / System';
  if (base.includes('keys')) return 'Operate / Credentials';
  if (base.includes('notifications')) return 'Operate / Activity';
  if (base.includes('domains')) return 'Service / Routing';
  if (base.includes('webhooks')) return 'Database / Automation';
  if (base.includes('delete')) return 'Service / Danger zone';
  if (base.includes('/new/') || base.includes('/databases/')) return 'Environment / Create';
  if (base.includes('/edit/')) return 'Service / Configuration';
  return 'Control plane';
}

function Control({ item, value, change }: {
  item: Field;
  value: z.infer<typeof inputValue>;
  change: (value: z.infer<typeof inputValue>) => void;
}) {
  const props = {
    label: item.label,
    required: item.required,
    disabled: item.disabled,
    description: item.help || undefined,
    error: item.errors[0],
  };
  const isMono = MONO_FIELD_NAMES.has(item.name) || item.name.endsWith('_path');
  const monoStyles = isMono ? { input: { fontFamily: 'var(--wg-font-mono)', fontSize: '12px' } } : undefined;
  const text = {
    ...props,
    value: String(value),
    onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => change(event.currentTarget.value),
  };

  switch (item.kind) {
    case 'checkbox':
      return (
        <WaggleBox pt={CHECKBOX_FIELD_OFFSET} style={{ minWidth: 0 }}>
          <WaggleCheckbox {...props} checked={value === true} onChange={(event) => change(event.currentTarget.checked)} />
        </WaggleBox>
      );
    case 'select':
      return <WaggleNativeSelect {...text} data={item.choices} />;
    case 'multiple':
      return (
        <WaggleBox pt={MULTIPLE_FIELD_OFFSET} style={{ minWidth: 0 }}>
          <WaggleStack gap={6}>
            <WaggleText size="sm" fw={600}>{item.label}</WaggleText>
            {item.choices.map((option) => (
              <WaggleCheckbox
                key={option.value}
                label={option.label}
                checked={Array.isArray(value) && value.includes(option.value)}
                disabled={item.disabled}
                onChange={(event) => {
                  const current = Array.isArray(value) ? value : [];
                  change(event.currentTarget.checked
                    ? [...current, option.value]
                    : current.filter((part) => part !== option.value));
                }}
              />
            ))}
            {item.help && <WaggleText size="xs" c="dimmed">{item.help}</WaggleText>}
            {item.errors[0] && <WaggleText size="xs" c="red">{item.errors[0]}</WaggleText>}
          </WaggleStack>
        </WaggleBox>
      );
    case 'textarea':
      return <WaggleTextarea {...text} autosize minRows={3} autoComplete="off" spellCheck={false} styles={monoStyles} />;
    case 'password':
      return <WagglePasswordInput {...text} autoComplete="new-password" />;
    default:
      return <WaggleTextInput {...text} type={item.kind} styles={monoStyles} />;
  }
}

function RepoPicker({ account, currentRepo, currentBranch, update }: {
  account: string;
  currentRepo: string;
  currentBranch: string;
  update: (name: string, value: string) => void;
}) {
  const [repos, setRepos] = useState<z.infer<typeof repository>[]>([]);
  const [branches, setBranches] = useState<string[]>([]);
  const [repoCursor, setRepoCursor] = useState('');
  const [repoRequest, setRepoRequest] = useState({ cursor: '' });
  const [repoBusy, setRepoBusy] = useState(true);
  const [repoProblem, setRepoProblem] = useState(false);
  const [branchCursor, setBranchCursor] = useState('');
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setRepos([]);
    setRepoCursor('');
    setRepoBusy(true);
    setRepoProblem(false);
    setRepoRequest({ cursor: '' });
  }, [account]);

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams({ cursor: repoRequest.cursor });
    fetch('/apps/connections/' + account + '/git/repositories/?' + query, {
      credentials: 'same-origin', signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) throw new Error('Repository request failed.');
        const page = picker.parse(await response.json());
        const items = z.array(repository).parse(page.items);
        if (controller.signal.aborted) return;
        setRepos((current) => repoRequest.cursor ? [...current, ...items] : items);
        setRepoCursor(page.next);
      })
      .catch(() => { if (!controller.signal.aborted) setRepoProblem(true); })
      .finally(() => { if (!controller.signal.aborted) setRepoBusy(false); });
    return () => controller.abort();
  }, [account, repoRequest]);

  function requestRepositories(cursor: string) {
    setRepoBusy(true);
    setRepoProblem(false);
    setRepoRequest({ cursor });
  }

  const loadBranches = useCallback(async (cursor: string) => {
    setProblem('');
    setBusy(true);
    try {
      const query = new URLSearchParams({ cursor, repository: currentRepo });
      const response = await fetch('/apps/connections/' + account + '/git/branches/?' + query, { credentials: 'same-origin' });
      if (!response.ok) throw new Error('Could not load branches.');
      const page = picker.parse(await response.json());
      const items = z.array(z.string()).parse(page.items);
      setBranches((current) => (cursor ? [...current, ...items] : items));
      setBranchCursor(page.next);
    } catch (error) {
      setProblem(error instanceof Error ? error.message : 'Unable to load Git provider data.');
    } finally {
      setBusy(false);
    }
  }, [account, currentRepo]);

  useEffect(() => {
    if (!currentRepo) {
      setBranches([]);
      setBranchCursor('');
      return;
    }
    setBranches([]);
    setBranchCursor('');
    void loadBranches('');
  }, [currentRepo, loadBranches]);

  return (
    <WaggleCard>
      <WaggleStack gap="sm">
        {repoBusy && <WaggleText size="sm" role="status">Loading repositories…</WaggleText>}
        {repoProblem && <WaggleAlert color="red">Could not load repositories for this connection.</WaggleAlert>}
        {!repoBusy && !repoProblem && repos.length === 0 && (
          <WaggleText size="sm" role="status">No repositories are available to this connection.</WaggleText>
        )}
        {problem && <WaggleAlert color="red">{problem}</WaggleAlert>}
        {repos.length > 0 && (
          <WaggleNativeSelect
            label="Choose repository"
            value={currentRepo}
            data={[
              { value: '', label: 'Select repository' },
              ...repos.map((repo) => ({ value: repo.url, label: repo.name })),
            ]}
            onChange={(event) => {
              const url = event.currentTarget.value;
                const selected = repos.find((item) => item.url === url);
                update('repository', url);
                update('git_branch', selected?.default_branch ?? '');
                update('revision', 'HEAD');
              setBranchCursor('');
              setBranches([]);
            }}
          />
        )}
        <WaggleGroup>
          {(repoProblem || repoCursor) && (
            <WaggleButton variant="default" size="xs" disabled={repoBusy}
              onClick={() => requestRepositories(repoProblem ? repoRequest.cursor : repoCursor)}>
              {repoProblem ? 'Retry repositories' : 'Load more repositories'}
            </WaggleButton>
          )}
          {currentRepo && (
            <WaggleButton variant="default" size="xs" disabled={busy} onClick={() => void loadBranches(branchCursor)}>
              {branchCursor ? 'Load more branches' : 'Refresh branches'}
            </WaggleButton>
          )}
        </WaggleGroup>
        {branches.length > 0 && (
          <WaggleNativeSelect
            label="Choose branch"
            description="Select the branch to deploy. Waggle resolves it to the latest commit at deployment time."
            value={currentBranch}
            data={['', ...(currentBranch && !branches.includes(currentBranch) ? [currentBranch] : []), ...branches]}
            onChange={(event) => { update('git_branch', event.currentTarget.value); update('revision', 'HEAD'); }}
          />
        )}
      </WaggleStack>
    </WaggleCard>
  );
}

function EnvironmentEditor({ value, change, changeMeta }: {
  value: string; change: (value: string) => void; changeMeta: (value: string) => void;
}) {
  const [items, setItems] = useState<NewVariable[]>(() => parseNewVariables(value));
  const [modalOpen, setModalOpen] = useState(false);
  const [editing, setEditing] = useState<number | null>(null);
  const [draft, setDraft] = useState<NewVariable>(emptyNewVariable);
  const [formError, setFormError] = useState('');

  function updateItems(next: NewVariable[]) {
    setItems(next);
    change(formatNewVariables(next));
    changeMeta(JSON.stringify(next));
  }

  function openAdd() {
    setEditing(null); setDraft({ ...emptyNewVariable }); setFormError(''); setModalOpen(true);
  }

  function openEdit(index: number) {
    const item = items[index];
    if (!item) return;
    setEditing(index); setDraft({ ...item }); setFormError(''); setModalOpen(true);
  }

  function saveDraft() {
    const valueLines = draft.value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    const looksLikePasted = valueLines.length > 1 || (!draft.name.trim() && /^[A-Za-z_][A-Za-z0-9_]*=/.test(valueLines[0] ?? ''));
    const pastedText = draft.name.includes('=') ? draft.name
      : draft.value_type !== 'multiline' && looksLikePasted ? draft.value : '';
    const pasted = pastedText ? parseNewVariables(pastedText) : [{ ...draft, name: draft.name.trim() }];
    if (!pasted.length || pasted.some((item) => !item.name)) {
      setFormError('Enter a valid variable name and value.'); return;
    }
    const next = [...items];
    if (editing !== null) next.splice(editing, 1, pasted[0]!);
    else next.push(...pasted);
    if (new Set(next.map((item) => item.name)).size !== next.length) {
      setFormError('Each variable name must be unique.'); return;
    }
    updateItems(next); setModalOpen(false);
  }

  function pasteMultiple(event: React.ClipboardEvent<HTMLInputElement>) {
    const parsed = parseNewVariables(event.clipboardData.getData('text'));
    if (parsed.length < 2 || editing !== null) return;
    if (new Set([...items, ...parsed].map((item) => item.name)).size !== items.length + parsed.length) {
      setFormError('Each variable name must be unique.');
      event.preventDefault();
      return;
    }
    event.preventDefault();
    updateItems([...items, ...parsed]); setModalOpen(false);
  }

  return (
    <WaggleStack gap="sm">
      <WaggleGroup justify="space-between" align="center">
        <WaggleText size="sm" c="dimmed">Add runtime and build variables as individual entries.</WaggleText>
        <WaggleButton variant="default" size="xs" leftSection={<Plus size={14} />} onClick={openAdd}>Add variable</WaggleButton>
      </WaggleGroup>
      {items.length === 0 ? <WaggleText size="sm" c="dimmed">No environment variables configured.</WaggleText> : (
        <div className="wg-table-wrap">
          <table className="wg-table">
            <thead><tr><th>Key</th><th>Value</th><th>Scope</th><th aria-label="Actions" /></tr></thead>
            <tbody>{items.map((item, index) => (
              <tr key={item.name}>
                <td><code>{item.name}</code></td>
                <td><code>{item.value}</code></td>
                <td><WaggleText size="xs" c="dimmed">{item.buildtime ? 'build' : ''}{item.buildtime && item.runtime ? ' · ' : ''}{item.runtime ? 'runtime' : ''}</WaggleText></td>
                <td><WaggleGroup gap="xs" justify="flex-end" wrap="nowrap">
                  <WaggleButton variant="subtle" size="xs" aria-label="Edit variable" onClick={() => openEdit(index)}><Pencil size={14} /></WaggleButton>
                  <WaggleButton variant="subtle" size="xs" color="red" aria-label="Delete variable" onClick={() => updateItems(items.filter((_, row) => row !== index))}><Trash2 size={14} /></WaggleButton>
                </WaggleGroup></td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
      <WaggleModal size="lg" opened={modalOpen} onClose={() => setModalOpen(false)} title={editing === null ? 'New environment variable' : 'Edit environment variable'}>
        <WaggleStack gap="md">
          {formError && <WaggleAlert color="red">{formError}</WaggleAlert>}
          <WaggleTextInput label="Name" description="Unique variable name, such as APP_MODE." required value={draft.name} placeholder="APP_MODE" onPaste={pasteMultiple} onChange={(event) => { const name = event.currentTarget.value; setDraft((current) => ({ ...current, name })); }} />
          <WaggleTextInput label="Value" description="The value is encrypted before it is stored." required value={draft.value} placeholder="production" onPaste={pasteMultiple} onChange={(event) => { const value = event.currentTarget.value; setDraft((current) => ({ ...current, value })); }} />
          <div className="wg-grid wg-grid-2">
            <WaggleNativeSelect label="Value type" description="Use multiline for values that contain line breaks." value={draft.value_type} data={[{ value: 'single', label: 'Single line' }, { value: 'multiline', label: 'Multiline' }]} onChange={(event) => { const value_type = event.currentTarget.value as NewVariable['value_type']; setDraft((current) => ({ ...current, value_type })); }} />
            <WaggleNativeSelect label="Interpolation" description="Choose whether $VARIABLE references are expanded." value={draft.interpolation} data={[{ value: 'interpolate', label: 'Interpolate $VARIABLES' }, { value: 'literal', label: 'Literal value' }]} onChange={(event) => { const interpolation = event.currentTarget.value as NewVariable['interpolation']; setDraft((current) => ({ ...current, interpolation })); }} />
          </div>
          <div className="wg-grid wg-grid-2">
            <WaggleCheckbox label="Available during build" description="Expose this variable while the image is built." checked={draft.buildtime} onChange={(event) => { const buildtime = event.currentTarget.checked; setDraft((current) => ({ ...current, buildtime })); }} />
            <WaggleCheckbox label="Available in the container" description="Expose this variable at runtime." checked={draft.runtime} onChange={(event) => { const runtime = event.currentTarget.checked; setDraft((current) => ({ ...current, runtime })); }} />
          </div>
          <WaggleGroup justify="flex-end">
            <WaggleButton variant="default" onClick={() => setModalOpen(false)}>Cancel</WaggleButton>
            <WaggleButton onClick={saveDraft}>{editing === null ? 'Add variable' : 'Save variable'}</WaggleButton>
          </WaggleGroup>
        </WaggleStack>
      </WaggleModal>
    </WaggleStack>
  );
}

function PanelSection({ section, accounts, submit, busy, mountFields, initialMounts, destructive }: {
  section: Panel['sections'][number];
  accounts: number[];
  submit: (values: Values) => void;
  busy: boolean;
  mountFields?: Field[];
  initialMounts?: Field[][];
  destructive?: boolean;
}) {
  const [values, setValues] = useState<Record<string, z.infer<typeof inputValue>>>({});
  const [mounts, setMounts] = useState(() => (initialMounts ?? []).map((items, key) => ({ key, items })));
  const [nextMount, setNextMount] = useState(mounts.length);
  const [dirty, setDirty] = useState(false);
  useUnsavedChanges(dirty);

  const account = String(values.connection ?? section.fields.find((item) => item.name === 'connection')?.value ?? '');
  const repo = String(values.repository ?? section.fields.find((item) => item.name === 'repository')?.value ?? '');
  const branch = String(values.git_branch ?? section.fields.find((item) => item.name === 'git_branch')?.value ?? '');
  const longForm = section.fields.length >= 6 || !!mountFields;
  const formDisabled = section.fields.length > 0 && section.fields.every((item) => item.disabled);
  const groups = section.groups ?? [];
  const groupedNames = new Set(groups.flatMap((group) => group.names));
  const environmentField = section.fields.find((item) => item.name === 'variables');
  const pickerActive = accounts.includes(Number(account));
  const ungroupedFields = section.fields.filter((item) =>
    !groupedNames.has(item.name) && item.name !== 'variables' && !(pickerActive && item.name === 'git_branch')
  );

  function update(name: string, value: z.infer<typeof inputValue>) {
    setDirty(true);
    setValues((current) => ({ ...current, [name]: value }));
  }

  function fieldValue(item: Field): z.infer<typeof inputValue> {
    const current = values[item.name];
    if (current !== undefined) return current;
    if (item.name === 'revision' && pickerActive && !item.value) return 'HEAD';
    return item.value;
  }

  function renderField(item: Field) {
    return (
      <Control
        key={item.name}
        item={item}
        value={fieldValue(item)}
        change={(value) => {
          update(item.name, value);
          if (item.name === 'connection') {
            const oauthConnection = accounts.includes(Number(value));
            update('repository', oauthConnection ? '' : values.repository ?? '');
            update('git_branch', oauthConnection ? '' : values.git_branch ?? '');
            update('revision', oauthConnection ? 'HEAD' : values.revision ?? '');
          }
        }}
      />
    );
  }

  function visibleMountFields(items: Field[]) {
    const typeField = items.find((item) => item.name.endsWith('-type'));
    const type = typeField && (values[typeField.name] ?? typeField.value);
    const typeFields = type === 'bind' ? ['source'] : type === 'tmpfs' ? ['size_mb'] : ['name', 'driver'];
    const visibleFields = ['type', 'target', 'read_only', ...typeFields];
    return items.filter((item) => visibleFields.includes(item.name.split('-').at(-1) ?? ''));
  }

  return (
    <FormSection title={groups.length ? 'Service configuration' : section.submit}>
      <form
        className={longForm ? 'wg-form wg-form-wide' : 'wg-form'}
        onChange={() => setDirty(true)}
        onSubmit={(event) => {
          event.preventDefault();
          if (busy) return;
          const data: Values = { ...section.fixed };
          for (const item of section.fields) {
            if (item.disabled) continue;
            const value = fieldValue(item);
            if (value === false) continue;
            data[item.name] = value === true ? 'on' : value as string | string[];
          }
          if (mountFields) {
            data['mounts-TOTAL_FORMS'] = String(mounts.length);
            data['mounts-INITIAL_FORMS'] = '0';
            mounts.forEach(({ items }, index) => visibleMountFields(items).forEach((item) => {
              const value = values[item.name] ?? item.value;
              if (!item.disabled && value !== false) {
                data[item.name.replace(/^mounts-\d+-/, 'mounts-' + index + '-')] = value === true ? 'on' : value;
              }
            }));
          }
          if (typeof values.variables_items === 'string') data.variables_items = values.variables_items;
          setDirty(false);
          submit(data);
        }}
      >
        <WaggleStack gap="md">
          {section.errors.map((message) => <WaggleAlert key={message} color="red">{message}</WaggleAlert>)}
          {longForm ? <ServiceFieldGrid>{ungroupedFields.map(renderField)}</ServiceFieldGrid> : ungroupedFields.map(renderField)}
          {ungroupedFields.some((item) => item.name === 'connection') && pickerActive && (
            <RepoPicker account={account} currentRepo={repo} currentBranch={branch} update={update} />
          )}
          {groups.map(({ title, names }) => (
            <FormSection key={title} title={title}>
              <WaggleStack gap="sm">
                {names.includes('variables') && environmentField && (
                  <EnvironmentEditor
                    value={String(values.variables ?? environmentField.value)}
                    change={(value) => update('variables', value)}
                    changeMeta={(value) => update('variables_items', value)}
                  />
                )}
                <ServiceFieldGrid>
                  {section.fields.filter((item) => names.includes(item.name) && item.name !== 'variables').map(renderField)}
                </ServiceFieldGrid>
              </WaggleStack>
            </FormSection>
          ))}
          {mountFields && (
            <FormSection title="Volumes" description="Mount a named volume, a host path, or temporary memory.">
              <WaggleStack gap="sm">
                <WaggleGroup justify="space-between" align="center">
                  <WaggleButton
                    variant="default"
                    size="xs"
                    disabled={mounts.length >= 16}
                    onClick={() => {
                      setDirty(true);
                      setMounts((current) => [...current, {
                        key: nextMount,
                        items: mountFields
                          .filter((item) => !item.name.endsWith('-DELETE'))
                          .map((item) => ({ ...item, name: item.name.replace('__prefix__', String(nextMount)) })),
                      }]);
                      setNextMount((current) => current + 1);
                    }}
                  >
                    Add mount
                  </WaggleButton>
                </WaggleGroup>
                {mounts.map(({ key, items }, index) => (
                  <WaggleCard key={key}>
                    <WaggleStack gap="sm">
                      <ServiceFieldGrid>
                        {visibleMountFields(items).map((item) => {
                          const errors = initialMounts?.[index]?.find((submitted) =>
                            submitted.name.replace(/^mounts-\d+-/, '') === item.name.replace(/^mounts-\d+-/, '')
                          )?.errors;
                          return renderField({ ...item, errors: errors ?? item.errors });
                        })}
                      </ServiceFieldGrid>
                      <div>
                        <WaggleButton
                          variant="default"
                          size="xs"
                          onClick={() => {
                            setDirty(true);
                            setMounts((current) => current.filter((part) => part.key !== key));
                          }}
                        >
                          Remove mount
                        </WaggleButton>
                      </div>
                    </WaggleStack>
                  </WaggleCard>
                ))}
              </WaggleStack>
            </FormSection>
          )}
          {longForm && dirty ? (
            <StickyActionBar dirty={dirty} hint="Unsaved form changes">
              <WaggleButton type="submit" color={destructive ? 'red' : undefined} loading={busy} disabled={busy || formDisabled}>
                {section.submit}
              </WaggleButton>
            </StickyActionBar>
          ) : (
            <FormActions>
              <WaggleButton type="submit" color={destructive ? 'red' : undefined} loading={busy} disabled={busy || formDisabled}>
                {section.submit}
              </WaggleButton>
            </FormActions>
          )}
        </WaggleStack>
      </form>
    </FormSection>
  );
}

function SecretBox({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      /* Clipboard unavailable. */
    }
  }

  return (
    <WaggleAlert color="yellow" title="One-time credential">
      <WaggleStack gap="xs">
        <WaggleText size="xs">Store this value now. Waggle will not display it again after you leave this page.</WaggleText>
        <WaggleGroup align="end" wrap="wrap">
          <div style={{ flex: '1 1 260px' }}>
            <WaggleTextInput
              label="Copy this credential now"
              value={value}
              readOnly
              autoComplete="off"
              styles={{ input: { fontFamily: 'var(--wg-font-mono)', fontSize: '12px' } }}
            />
          </div>
          <WaggleButton
            variant="default"
            size="sm"
            leftSection={copied ? <Check size={14} strokeWidth={1.75} /> : <Copy size={14} strokeWidth={1.75} />}
            onClick={() => void copy()}
          >
            {copied ? 'Copied' : 'Copy'}
          </WaggleButton>
        </WaggleGroup>
      </WaggleStack>
    </WaggleAlert>
  );
}

type TeamData = z.infer<typeof teamSchema>;

function groupedPermissions(permissions: TeamData['permissions']) {
  return permissions.reduce<Record<string, TeamData['permissions']>>((groups, permission) => {
    (groups[permission.group] ??= []).push(permission);
    return groups;
  }, {});
}

function TeamAccessPanel({ team, csrf, onChanged }: {
  team: TeamData;
  csrf: string;
  onChanged: () => void;
}) {
  const [rolePermissions, setRolePermissions] = useState<Record<number, string[]>>(
    () => Object.fromEntries(team.roles.map((role) => [role.id, role.permissions])),
  );
  const [memberRoles, setMemberRoles] = useState<Record<number, string>>(
    () => Object.fromEntries(team.members.map((member) => [member.id, member.role_id ? String(member.role_id) : ''])),
  );
  const [memberOverrides, setMemberOverrides] = useState<Record<number, Record<string, string>>>(() =>
    Object.fromEntries(team.members.map((member) => [member.id, Object.fromEntries(
      Object.entries(member.overrides).map(([code, value]) => [code, value ? 'allow' : 'deny']),
    )])),
  );
  const [roleName, setRoleName] = useState('');
  const [roleDescription, setRoleDescription] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');

  async function request(path: string, method: 'POST' | 'PATCH' | 'DELETE', body?: unknown) {
    const response = await fetch('/api/ui/v1/' + path, {
      method,
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (!response.ok) {
      const payload = await response.json().catch(() => ({}));
      throw new Error(typeof payload.error === 'string' ? payload.error : 'Could not save access settings.');
    }
  }

  async function saveRole(role: z.infer<typeof teamRole>) {
    setBusy('role-' + role.id); setError('');
    try {
      await request('team/roles/' + role.id + '/', 'PATCH', {
        name: role.name, description: role.description, permissions: rolePermissions[role.id] ?? role.permissions,
      });
      onChanged();
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not save role.'); }
    finally { setBusy(''); }
  }

  async function createRole(event: React.FormEvent) {
    event.preventDefault();
    if (!roleName.trim()) return;
    setBusy('create-role'); setError('');
    try {
      await request('team/roles/', 'POST', { name: roleName, description: roleDescription, permissions: [] });
      setRoleName(''); setRoleDescription(''); onChanged();
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not create role.'); }
    finally { setBusy(''); }
  }

  async function saveMember(member: z.infer<typeof teamMember>) {
    setBusy('member-' + member.id); setError('');
    const overrides = Object.fromEntries(Object.entries(memberOverrides[member.id] ?? {})
      .filter(([, value]) => value !== 'inherit')
      .map(([code, value]) => [code, value === 'allow']));
    try {
      await request('team/members/' + member.id + '/access/', 'PATCH', {
        role: memberRoles[member.id] ? Number(memberRoles[member.id]) : null, overrides,
      });
      onChanged();
    } catch (caught) { setError(caught instanceof Error ? caught.message : 'Could not save member access.'); }
    finally { setBusy(''); }
  }

  function toggleRolePermission(role: z.infer<typeof teamRole>, code: string) {
    const current = rolePermissions[role.id] ?? role.permissions;
    setRolePermissions((all) => ({ ...all, [role.id]: current.includes(code) ? current.filter((item) => item !== code) : [...current, code] }));
  }

  return (
    <WaggleStack gap="lg">
      <Section title="Roles" hint="Create reusable permission sets. Owners always retain full access.">
        <WaggleStack gap="sm">
          {team.roles.map((role) => (
            <WaggleCard key={role.id}>
              <WaggleStack gap="sm">
                <WaggleGroup justify="space-between" align="center">
                  <div><WaggleText fw={700}>{role.name}</WaggleText><WaggleText size="xs" c="dimmed">{role.description || 'No description'} · {role.members ?? 0} member{role.members === 1 ? '' : 's'}</WaggleText></div>
                  {role.system && <StatusBadge state="ready" label="System" />}
                </WaggleGroup>
                {role.system ? <WaggleText size="sm" c="dimmed">The Owner role has every permission and cannot be edited.</WaggleText> : (
                  <>
                    {Object.entries(groupedPermissions(team.permissions)).map(([group, permissions]) => (
                      <WaggleStack key={group} gap="xs">
                        <WaggleText size="xs" fw={700}>{group}</WaggleText>
                        <WaggleGroup gap="md" wrap="wrap">
                          {permissions.map((permission) => (
                            <WaggleCheckbox key={permission.codename} label={permission.label}
                              checked={(rolePermissions[role.id] ?? role.permissions).includes(permission.codename)}
                              onChange={() => toggleRolePermission(role, permission.codename)} />
                          ))}
                        </WaggleGroup>
                      </WaggleStack>
                    ))}
                    <WaggleButton size="xs" loading={busy === 'role-' + role.id} onClick={() => void saveRole(role)}>Save role permissions</WaggleButton>
                  </>
                )}
              </WaggleStack>
            </WaggleCard>
          ))}
          <form onSubmit={(event) => void createRole(event)}>
            <WaggleCard>
              <WaggleStack gap="sm">
                <WaggleText fw={700}>Create a role</WaggleText>
                <WaggleGroup grow align="end">
                  <WaggleTextInput label="Role name" value={roleName} onChange={(event) => setRoleName(event.currentTarget.value)} placeholder="Deploy operator" />
                  <WaggleTextInput label="Description" value={roleDescription} onChange={(event) => setRoleDescription(event.currentTarget.value)} placeholder="Can deploy services" />
                  <WaggleButton type="submit" loading={busy === 'create-role'}>Create role</WaggleButton>
                </WaggleGroup>
              </WaggleStack>
            </WaggleCard>
          </form>
        </WaggleStack>
      </Section>
      <Section title="Member access" hint="Overrides apply to one member only, even when members share a role.">
        <WaggleStack gap="sm">
          {team.members.map((member) => (
            <WaggleCard key={member.id}>
              <WaggleStack gap="sm">
                <WaggleGroup justify="space-between" align="center">
                  <div><WaggleText fw={700}>{member.username}</WaggleText><WaggleText size="xs" c="dimmed">{member.email || 'No email'}{member.owner ? ' · Owner' : ''}</WaggleText></div>
                  <WaggleNativeSelect label="Role" value={memberRoles[member.id] ?? ''} disabled={member.owner}
                    data={[{ value: '', label: 'No role' }, ...team.roles.map((role) => ({ value: String(role.id), label: role.name }))]}
                    onChange={(event) => { const role = event.currentTarget.value; setMemberRoles((all) => ({ ...all, [member.id]: role })); }} />
                </WaggleGroup>
                {!member.owner && Object.entries(groupedPermissions(team.permissions)).map(([group, permissions]) => (
                  <WaggleStack key={group} gap="xs">
                    <WaggleText size="xs" fw={700}>{group}</WaggleText>
                    <WaggleGroup gap="sm" wrap="wrap">
                      {permissions.map((permission) => (
                        <WaggleNativeSelect key={permission.codename} label={permission.label}
                          value={memberOverrides[member.id]?.[permission.codename] ?? 'inherit'}
                          data={[{ value: 'inherit', label: 'Inherit role' }, { value: 'allow', label: 'Allow' }, { value: 'deny', label: 'Deny' }]}
                          onChange={(event) => { const override = event.currentTarget.value; setMemberOverrides((all) => ({ ...all, [member.id]: { ...(all[member.id] ?? {}), [permission.codename]: override } })); }} />
                      ))}
                    </WaggleGroup>
                  </WaggleStack>
                ))}
                {!member.owner && <WaggleButton size="xs" loading={busy === 'member-' + member.id} onClick={() => void saveMember(member)}>Save member access</WaggleButton>}
              </WaggleStack>
            </WaggleCard>
          ))}
        </WaggleStack>
      </Section>
      {error && <WaggleAlert color="red">{error}</WaggleAlert>}
    </WaggleStack>
  );
}

type AuditCategory = 'all' | 'deploy' | 'service' | 'team' | 'server';

export function ManagementPanel({ bootstrap }: { bootstrap: Bootstrap }) {
  const base = bootstrap.panelPath ?? '';
  const [data, setData] = useState<Panel>();
  const [problem, setProblem] = useState('');
  const [statusCode, setStatusCode] = useState<number>();
  const [busy, setBusy] = useState(false);
  const [pending, setPending] = useState<{ label: string; fields: Values; endpoint?: string }>();
  const [filter, setFilter] = useState('');
  const [auditCat, setAuditCat] = useState<AuditCategory>('all');

  useEffect(() => {
    const controller = new AbortController();
    fetch('/api/ui/v1/' + base + window.location.search, { signal: controller.signal })
      .then(async (response) => {
        if (!response.ok) {
          setStatusCode(response.status);
          throw new Error('This management page is unavailable.');
        }
        setStatusCode(response.status);
        setData(panelSchema.parse(await response.json()));
      })
      .catch((caught: unknown) => {
        if (!controller.signal.aborted) {
          setProblem(caught instanceof Error ? caught.message : 'Could not load page.');
        }
      });
    return () => controller.abort();
  }, [base]);

  async function save(fields: Values, endpoint?: string) {
    if (busy) return;
    setBusy(true);
    setProblem('');
    try {
      const path = endpoint ? 'panels/' + endpoint : base + window.location.search;
      const response = await fetch('/api/ui/v1/' + path, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': bootstrap.csrf },
        body: JSON.stringify(fields),
      });
      const json: unknown = await response.json();
      const next = redirect.safeParse(json);
      if (response.ok && next.success) {
        if (next.data.url === window.location.pathname) window.location.reload();
        else window.location.assign(next.data.url);
        return;
      }
      const panel = panelSchema.safeParse(json);
      if (panel.success) {
        setData(panel.data);
        return;
      }
      throw new Error('Could not save this change.');
    } catch (caught) {
      setProblem(caught instanceof Error ? caught.message : 'Could not save this change.');
    } finally {
      setBusy(false);
    }
  }

  function isDestructiveAction(label: string) {
    return /delete|remove|revoke|disable/i.test(label);
  }

  function actionButton(item: z.infer<typeof action>) {
    const danger = isDestructiveAction(item.label);
    return (
      <WaggleButton
        key={item.label}
        disabled={busy}
        variant="default"
        size="xs"
        color={danger ? 'red' : undefined}
        onClick={() => setPending(item)}
      >
        {item.label}
      </WaggleButton>
    );
  }

  const isAudit = base.startsWith('panels/audit');
  const isTeam = base.startsWith('panels/team');
  const isDelete = base.endsWith('/delete/');
  const needle = filter.trim().toLowerCase();

  const visibleRows = (data?.rows ?? []).filter((row) => {
    if (isAudit && auditCat !== 'all' && !row.title.toLowerCase().includes(auditCat)) return false;
    if (!needle) return true;
    return row.title.toLowerCase().includes(needle) || (row.detail ?? '').toLowerCase().includes(needle);
  });
  const showFilter = (data?.rows.length ?? 0) > 6 || isAudit;

  return (
    <WaggleStack gap="lg">
      <PageHeader
        eyebrow={panelEyebrow(base)}
        title={data?.title ?? 'Management'}
        actions={data?.links.length ? (
          <WaggleGroup>
            {data.links.slice(0, 3).map((item) => (
              <WaggleButton key={item.href} component="a" href={item.href} variant="default">{item.label}</WaggleButton>
            ))}
          </WaggleGroup>
        ) : undefined}
      />

      {problem && !data && (
        statusCode === 404
          ? <MissingState />
          : statusCode === 403
            ? <UnavailableState />
            : <ErrorState title="This management page could not load" description={problem} onRetry={() => window.location.reload()} />
      )}
      {problem && data && <WaggleAlert color="red">{problem}</WaggleAlert>}
      {!data && !problem && <LoadingState label="Loading management page" rows={3} />}

      {data?.note && (
        <WaggleAlert color={isDelete ? 'red' : 'blue'}>
          {data.note}
        </WaggleAlert>
      )}
      {data?.secret && <SecretBox value={data.secret} />}

      {(data?.action || data?.secondary_action) && (
        <WaggleGroup>
          {data?.action && actionButton(data.action)}
          {data?.secondary_action && actionButton(data.secondary_action)}
        </WaggleGroup>
      )}

      {data && data.rows.length === 0 && data.sections.length === 0 && !data.note && !data.secret && (
        <EmptyState
          title="Nothing here yet"
          description={data.links.length ? 'Use the action above to create the first entry.' : 'There is nothing to show here yet.'}
        />
      )}

      {data?.sections.map((section) => (
        <PanelSection
          key={section.submit}
          section={section}
          accounts={data.git_accounts ?? []}
          mountFields={data.mount_fields}
          initialMounts={data.mounts}
          destructive={isDelete}
          submit={(fields) => void save(fields)}
          busy={busy}
        />
      ))}

      {isTeam && data?.team && (
        <TeamAccessPanel team={data.team} csrf={bootstrap.csrf} onChanged={() => window.location.reload()} />
      )}

      {data?.delete_domain && (
        <section className="wg-card wg-card--danger">
          <h2 className="wg-card-title">Danger zone</h2>
          <WaggleText size="sm" c="dimmed">Deleting this domain removes its edge proxy route on the next reconciliation.</WaggleText>
          <div>{actionButton({ label: 'Delete domain', fields: { action: 'delete' } })}</div>
        </section>
      )}

      {data && data.rows.length > 0 && !isTeam && (
        <Section title={isTeam ? 'Team roster' : data.sections.length > 0 ? 'Entries' : undefined}>
          {showFilter && (
            <div className="wg-toolbar">
              <SearchField value={filter} onChange={setFilter} label="Filter entries" placeholder="Filter by action, actor, or target…" />
              {isAudit && (
                <FilterChips
                  label="Audit category"
                  value={auditCat}
                  onChange={setAuditCat}
                  options={[
                    { value: 'all', label: 'All', count: data.rows.length },
                    { value: 'deploy', label: 'Deploys' },
                    { value: 'service', label: 'Services' },
                    { value: 'team', label: 'Team' },
                    { value: 'server', label: 'Servers' },
                  ]}
                />
              )}
              <span className="wg-spacer" />
              <span className="wg-count">{visibleRows.length} of {data.rows.length} shown</span>
            </div>
          )}

          {visibleRows.length === 0 ? (
            <EmptyState
              icon={<SearchX size={20} strokeWidth={1.75} />}
              title="No matching entries"
              description="No entries match the current filter."
              actions={
                <WaggleButton variant="default" onClick={() => { setFilter(''); setAuditCat('all'); }}>
                  Clear filter
                </WaggleButton>
              }
            />
          ) : isAudit ? (
            <div className="wg-table-wrap">
              <table className="wg-table" data-sticky="true">
                <thead>
                  <tr>
                    <th scope="col">Timestamp</th>
                    <th scope="col">Action</th>
                    <th scope="col">Actor</th>
                    <th scope="col">Target</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((row, index) => {
                    const [timestamp = '', actor = 'System', ...rest] = (row.detail ?? '').split(' · ');
                    const target = rest.join(' · ') || '—';
                    return (
                      <tr key={index}>
                        <td><code className="wg-mono">{timestamp}</code></td>
                        <td><span className="wg-badge wg-mono">{row.title}</span></td>
                        <td>{actor}</td>
                        <td>{target}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : isTeam ? (
            <div className="wg-table-wrap">
              <table className="wg-table">
                <thead>
                  <tr>
                    <th scope="col">Member</th>
                    <th scope="col">Role</th>
                    <th scope="col" className="wg-numeric"><span className="wg-visually-hidden">Actions</span></th>
                  </tr>
                </thead>
                <tbody>
                  {visibleRows.map((row, index) => (
                    <tr key={index}>
                      <td><span className="wg-list-title">{row.title}</span></td>
                      <td><StatusBadge state={row.detail === 'Owner' ? 'ready' : 'active'} label={row.detail} /></td>
                      <td className="wg-numeric">
                        {row.actions && <WaggleGroup gap="xs" justify="flex-end">{row.actions.map(actionButton)}</WaggleGroup>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="wg-rows-panel">
              {visibleRows.map((row, index) => (
                <ResourceRow
                  key={index}
                  title={row.title}
                  href={row.href}
                  detail={row.detail}
                  trailing={row.actions && <WaggleGroup gap="xs">{row.actions.map(actionButton)}</WaggleGroup>}
                />
              ))}
            </div>
          )}
        </Section>
      )}

      {!!data?.pages && data.pages > 1 && (
        <PaginationControls
          page={data.page ?? 1}
          pages={data.pages}
          buildHref={(nextPage) => '?page=' + nextPage}
        />
      )}

      {pending && (
        <ConfirmDialog
          opened
          onClose={() => setPending(undefined)}
          onConfirm={() => {
            void save(pending.fields, pending.endpoint);
            setPending(undefined);
          }}
          tone={isDestructiveAction(pending.label) ? 'danger' : 'brand'}
          title={pending.label}
          description={
            <span>
              Run <strong>{pending.label}</strong> on <strong>{data?.title ?? 'this resource'}</strong>?
              {isDestructiveAction(pending.label)
                ? ' Affected configuration or access will be removed immediately.'
                : ' Confirm that this change is intended.'}
            </span>
          }
          confirmLabel={pending.label}
          busy={busy}
        />
      )}
    </WaggleStack>
  );
}
