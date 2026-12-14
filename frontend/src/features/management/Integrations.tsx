import { useEffect, useRef, useState } from 'react';
import { z } from 'zod';

import { request, useResource } from '@/lib/api/client';
import { useUnsavedChanges } from '@/lib/hooks';
import { integrationsPath } from '@/lib/routes';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  ConfirmDialog, ErrorState, FormActions, FormSection, LoadingState, PageHeader,
  ResourceRow, Section, StatusBadge, WaggleAlert, WaggleButton, WaggleGroup, WagglePasswordInput,
  WaggleStack, WaggleTextInput,
} from '@/ui';

import { StorageConnections } from './BackupStorage';

const git = z.object({
  providers: z.array(z.object({ id: z.string(), name: z.string(), enabled: z.boolean() })),
  accounts: z.array(z.object({ id: z.number(), name: z.string(), oauth_provider: z.string() })),
  environment: z.string(),
});
const registry = z.object({
  id: z.number(), name: z.string(), host: z.string(), username: z.string(), registry_namespace: z.string(),
});
const registries = z.array(registry);
const registryResponse = z.union([registry, registries]);
const registryInput = registry.omit({ id: true }).extend({
  name: z.string().trim().min(1), host: z.string().trim().min(1), credential: z.string().max(4096),
});

const registryList = integrationsPath + '#registries';

export function Integrations({ bootstrap }: { bootstrap: Bootstrap }) {
  const manage = bootstrap.integrationPermissions.includes('integrations.manage');

  useEffect(() => {
    // The destination is mounted after the browser's initial fragment navigation.
    const id = window.location.hash.slice(1);
    if (['git', 'registries', 's3'].includes(id)) document.getElementById(id)?.scrollIntoView();
  }, []);

  return (
    <WaggleStack className="wg-integrations" gap="xl">
      <PageHeader eyebrow="Operate" title="Integrations" />
      {manage && <GitConnections bootstrap={bootstrap} />}
      {manage && <Registries />}
      {bootstrap.integrationPermissions.includes('backups.view') && <StorageConnections bootstrap={bootstrap} />}
    </WaggleStack>
  );
}

function GitConnections({ bootstrap }: { bootstrap: Bootstrap }) {
  const { data, error, reload } = useResource('integrations/' + window.location.search, git);
  const [disconnect, setDisconnect] = useState<z.infer<typeof git>['accounts'][number]>();
  const disconnectForm = useRef<HTMLFormElement>(null);
  const query = data?.environment ? '?environment=' + encodeURIComponent(data.environment) : '';

  return (
    <Section
      id="git"
      title="Git integrations"
      hint="Connect a Git account to deploy from its repositories."
      actions={data?.environment && (
        <WaggleButton component="a" href={'/apps/environments/' + data.environment + '/new/git/'} variant="default">
          Back to service setup
        </WaggleButton>
      )}
    >
      {(error && data) && <WaggleAlert color="red">{error.message}</WaggleAlert>}
      {!data && !error && <LoadingState label="Loading Git integrations" rows={2} />}
      {error && !data && (
        <ErrorState title="Git integrations could not load" description={error.message} onRetry={reload} />
      )}

      {data && (
        <>
          <div className="wg-rows-panel">
            {data.providers.map((provider) => (
              <ResourceRow
                key={provider.id}
                title={provider.name}
                detail={provider.enabled ? 'OAuth configured and ready to connect.' : 'OAuth client settings are required before connecting.'}
                trailing={
                  <WaggleGroup gap="xs">
                    <StatusBadge
                      state={provider.enabled ? 'ready' : 'pending'}
                      label={provider.enabled ? 'Ready' : 'OAuth setup required'}
                    />
                    {bootstrap.owner && (
                      <WaggleButton
                        component="a"
                        href={'/apps/git-integrations/' + provider.id + '/setup/' + query}
                        variant="default"
                        size="xs"
                      >
                        OAuth client settings
                      </WaggleButton>
                    )}
                    {provider.enabled && (
                      <form method="post" action={'/apps/connections/git/' + provider.id + '/connect/'}>
                        <input type="hidden" name="csrfmiddlewaretoken" value={bootstrap.csrf} />
                        <input type="hidden" name="environment" value={data.environment} />
                        <WaggleButton type="submit" size="xs">Add {provider.name}</WaggleButton>
                      </form>
                    )}
                  </WaggleGroup>
                }
              />
            ))}
          </div>

          {data.accounts.length > 0 && (
            <Section title="Connected accounts">
              <div className="wg-rows-panel">
                {data.accounts.map((account) => (
                  <ResourceRow
                    key={account.id}
                    title={account.name}
                    detail={account.oauth_provider}
                    trailing={
                      <WaggleGroup gap="xs">
                        <StatusBadge state="active" label="Connected" />
                        <WaggleButton variant="default" size="xs" onClick={() => setDisconnect(account)}>
                          Disconnect
                        </WaggleButton>
                      </WaggleGroup>
                    }
                  />
                ))}
              </div>
            </Section>
          )}
        </>
      )}

      <form
        ref={disconnectForm}
        method="post"
        hidden
        action={disconnect ? '/apps/connections/' + disconnect.id + '/git/disconnect/' : ''}
      >
        <input type="hidden" name="csrfmiddlewaretoken" value={bootstrap.csrf} />
      </form>
      <ConfirmDialog
        opened={!!disconnect}
        onClose={() => setDisconnect(undefined)}
        onConfirm={() => disconnectForm.current?.submit()}
        title={`Disconnect ${disconnect?.name ?? 'Git account'}?`}
        description={
          <span>
            Disconnect <strong>{disconnect?.name ?? 'this account'}</strong> ({disconnect?.oauth_provider}).
            Services that pull or build from repositories under this account will fail future deployments until reconnected.
          </span>
        }
        confirmLabel="Disconnect account"
      />
    </Section>
  );
}

function Registries() {
  const { data, error, reload } = useResource('registries/', registries);

  return (
    <Section
      id="registries"
      title="Container registries"
      hint="Pull private images and push builds to a registry."
      actions={<WaggleButton component="a" href="/apps/connections/new/registry/">Add registry</WaggleButton>}
    >
      {(error && data) && <WaggleAlert color="red">{error.message}</WaggleAlert>}
      {!data && !error && <LoadingState label="Loading registries" rows={2} />}
      {error && !data && (
        <ErrorState title="Registries could not load" description={error.message} onRetry={reload} />
      )}
      {data && (
        <div className="wg-rows-panel">
          {data.length === 0 && <ResourceRow title="No registries configured" />}
          {data.map((item) => (
            <ResourceRow
              key={item.id}
              href={'/apps/connections/' + item.id + '/edit/'}
              title={item.name}
              detail={item.host + (item.registry_namespace ? ' / ' + item.registry_namespace : '')}
              trailing={
                <WaggleGroup gap="xs">
                  <StatusBadge state="ready" label={item.username ? 'Authenticated' : 'Public'} />
                  <WaggleButton component="a" href={'/apps/connections/' + item.id + '/edit/'} variant="default" size="xs">
                    Edit
                  </WaggleButton>
                </WaggleGroup>
              }
            />
          ))}
        </div>
      )}
    </Section>
  );
}

export function RegistryForm({ bootstrap }: { bootstrap: Bootstrap }) {
  const editing = bootstrap.screen === 'editRegistry';
  const endpoint = editing ? 'registries/' + bootstrap.id + '/' : 'registries/';
  const { data, error, reload } = useResource(endpoint, registryResponse);
  const initial = data && !Array.isArray(data) ? data : undefined;
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [dirty, setDirty] = useState(false);
  useUnsavedChanges(dirty);
  const removeForm = useRef<HTMLFormElement>(null);

  async function save(form: HTMLFormElement) {
    if (busy) return;
    const values = Object.fromEntries(new FormData(form));
    const parsed = registryInput.safeParse({ ...values, host: initial?.host ?? values.host });
    if (!parsed.success) {
      setProblem('Enter a name and registry host.');
      return;
    }
    setBusy(true);
    setProblem('');
    try {
      const item = await request(endpoint, z.object({ id: z.number() }), undefined, {
        body: parsed.data, csrf: bootstrap.csrf,
      });
      const query = new URLSearchParams(window.location.search);
      const environment = query.get('environment');
      const returnTo = !editing && environment && /^\d+$/.test(environment)
        ? '/apps/environments/' + environment + '/new/' + (query.get('for') === 'build'
          ? 'git/?build_registry=' + item.id : 'registry/')
        : registryList;
      setDirty(false);
      window.location.assign(returnTo);
    } catch (caught) {
      setProblem(caught instanceof Error ? caught.message : 'Could not save registry.');
      setBusy(false);
    }
  }

  return (
    <WaggleStack gap="lg">
      <PageHeader
        eyebrow="Operate / Images"
        title={editing ? 'Edit registry' : 'Add registry'}
        actions={<WaggleButton component="a" href={registryList} variant="default">Integrations</WaggleButton>}
      />
      {(problem || error) && <WaggleAlert color="red">{problem || error?.message}</WaggleAlert>}
      {editing && !initial && !error && <LoadingState label="Loading registry" rows={2} />}
      {editing && !initial && error && (
        <ErrorState title="Registry could not load" description={error.message} onRetry={reload} />
      )}
      {(!editing || initial) && (
        <FormSection title="Registry connection" description="Credentials are stored encrypted and never displayed again.">
          <form
            className="wg-form"
            onChange={() => setDirty(true)}
            onSubmit={(event) => { event.preventDefault(); void save(event.currentTarget); }}
          >
            <WaggleStack gap="sm">
              <WaggleTextInput name="name" label="Name" required defaultValue={initial?.name} />
              <WaggleTextInput name="host" label="Registry host" required defaultValue={initial?.host} disabled={editing} />
              <WaggleTextInput name="registry_namespace" label="Image namespace" defaultValue={initial?.registry_namespace} />
              <WaggleTextInput name="username" label="Username" defaultValue={initial?.username} />
              <WagglePasswordInput
                name="credential"
                label="Password or access token"
                autoComplete="new-password"
                description={editing ? 'Leave blank to keep the current credential.' : 'Leave both credentials blank for a public registry.'}
              />
              <FormActions>
                <WaggleButton type="submit" loading={busy} disabled={busy}>Save registry</WaggleButton>
                {editing && (
                  <WaggleButton variant="default" color="red" onClick={() => setConfirmRemove(true)}>
                    Remove registry
                  </WaggleButton>
                )}
              </FormActions>
            </WaggleStack>
          </form>
        </FormSection>
      )}

      <form ref={removeForm} method="post" hidden action={'/apps/connections/' + bootstrap.id + '/remove/'}>
        <input type="hidden" name="csrfmiddlewaretoken" value={bootstrap.csrf} />
      </form>
      <ConfirmDialog
        opened={confirmRemove}
        onClose={() => setConfirmRemove(false)}
        onConfirm={() => removeForm.current?.submit()}
        title={`Remove ${initial?.name ?? 'registry'}?`}
        description={
          <span>
            Remove <strong>{initial?.name ?? 'this registry'}</strong> (<code>{initial?.host}</code>) and its stored credentials.
            Services that pull or push through it will fail deployments until assigned a replacement registry.
          </span>
        }
        confirmLabel="Remove registry"
      />
    </WaggleStack>
  );
}

const oauthSetup = z.object({
  name: z.string(), client_id: z.string(), redirect_uri: z.string(), environment: z.string(),
});

export function OAuthSetup({ bootstrap }: { bootstrap: Bootstrap }) {
  const { data, error, reload } = useResource('integrations/' + bootstrap.provider + '/setup/' + window.location.search, oauthSetup);
  const [dirty, setDirty] = useState(false);
  useUnsavedChanges(dirty);

  return (
    <WaggleStack gap="lg">
      <PageHeader
        eyebrow="Operate / Source control"
        title={data ? data.name + ' OAuth settings' : 'OAuth settings'}
        actions={<WaggleButton component="a" href={integrationsPath + window.location.search + '#git'} variant="default">Integrations</WaggleButton>}
      />
      {(error && data) && <WaggleAlert color="red">{error.message}</WaggleAlert>}
      {!data && !error && <LoadingState label="Loading OAuth settings" rows={2} />}
      {error && !data && (
        <ErrorState title="OAuth settings could not load" description={error.message} onRetry={reload} />
      )}
      {data && (
        <FormSection title="OAuth application credentials" description="Register the callback URL below in your Git provider settings.">
          <form
            className="wg-form"
            method="post"
            action={window.location.pathname + window.location.search}
            onChange={() => setDirty(true)}
            onSubmit={() => setDirty(false)}
          >
            <WaggleStack gap="sm">
              <input type="hidden" name="csrfmiddlewaretoken" value={bootstrap.csrf} />
              <WaggleTextInput label="Callback URL" value={data.redirect_uri} readOnly styles={{ input: { fontFamily: 'var(--wg-font-mono)' } }} />
              <WaggleTextInput name="client_id" label="Client ID" defaultValue={data.client_id} required maxLength={255} />
              <WagglePasswordInput name="client_secret" label="Client secret" required maxLength={4096} autoComplete="new-password" />
              <FormActions>
                <WaggleButton type="submit">Save and connect</WaggleButton>
              </FormActions>
            </WaggleStack>
          </form>
        </FormSection>
      )}
    </WaggleStack>
  );
}
