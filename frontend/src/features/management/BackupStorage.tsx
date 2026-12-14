import { useState } from 'react';
import { z } from 'zod';

import { request, useResource } from '@/lib/api/client';
import { useUnsavedChanges } from '@/lib/hooks';
import type { Bootstrap } from '@/lib/api/contracts';
import {
  ConfirmDialog, EmptyState, ErrorState, FormActions, FormSection, LoadingState, PageHeader,
  ResourceRow, StatusBadge, WaggleAlert, WaggleButton, WaggleCheckbox, WaggleGroup,
  WagglePasswordInput, WaggleStack, WaggleTextInput,
} from '@/ui';

const connection = z.object({
  id: z.number(), name: z.string(), endpoint: z.string(), bucket: z.string(), region: z.string(),
  prefix: z.string(), access_key_id: z.string(), path_style: z.boolean(), configured: z.boolean(),
});
const connections = z.array(connection);
const response = z.union([connection, connections]);
const saved = z.object({ message: z.string().optional(), id: z.number().optional() });

export function BackupStorage({ bootstrap }: { bootstrap: Bootstrap }) {
  const editing = bootstrap.screen === 'editBackupStorage';
  const creating = bootstrap.screen === 'newBackupStorage';
  const endpoint = editing ? 'backup-storage/' + bootstrap.id + '/' : 'backup-storage/';
  const { data, error, reload } = useResource(endpoint, response);
  const initial = data && !Array.isArray(data) ? data : undefined;
  const items = Array.isArray(data) ? data : [];
  const [problem, setProblem] = useState('');
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [removeOpen, setRemoveOpen] = useState(false);
  useUnsavedChanges(dirty);

  async function save(form: HTMLFormElement) {
    if (busy) return;
    const values = Object.fromEntries(new FormData(form));
    const parsed = connection.omit({ id: true, configured: true }).extend({
      secret_access_key: z.string().max(4096),
    }).safeParse({
      ...values,
      endpoint: String(values.endpoint ?? ''),
      path_style: values.path_style === 'on',
    });
    if (!parsed.success || (!editing && !parsed.data.secret_access_key)) {
      setProblem('Enter a name, bucket, access key, and secret access key.');
      return;
    }
    setBusy(true);
    setProblem('');
    try {
      await request(endpoint, saved, undefined, { body: parsed.data, csrf: bootstrap.csrf });
      setDirty(false);
      window.location.assign('/apps/backup-storage/');
    } catch (caught) {
      setProblem(caught instanceof Error ? caught.message : 'Could not save the S3 connection.');
      setBusy(false);
    }
  }

  async function remove() {
    if (!editing || busy) return;
    setBusy(true);
    setProblem('');
    try {
      await request(endpoint, saved, undefined, { body: { action: 'delete' }, csrf: bootstrap.csrf });
      window.location.assign('/apps/backup-storage/');
    } catch (caught) {
      setProblem(caught instanceof Error ? caught.message : 'Could not remove the S3 connection.');
      setBusy(false);
      setRemoveOpen(false);
    }
  }

  if (!editing && !creating) {
    return (
      <WaggleStack gap="lg">
        <PageHeader
          eyebrow="Operate / Backups"
          title="S3 connections"
          description="Store database backup archives in Amazon S3 or an S3-compatible object store."
          actions={<WaggleButton component="a" href="/apps/backup-storage/new/">Add S3 connection</WaggleButton>}
        />
        {(error && data) && <WaggleAlert color="red">{error.message}</WaggleAlert>}
        {!data && !error && <LoadingState label="Loading S3 connections" rows={2} />}
        {error && !data && <ErrorState title="S3 connections could not load" description={error.message} onRetry={reload} />}
        {data && items.length === 0 && (
          <EmptyState title="No S3 connections configured" description="Add a destination before scheduling database backups." />
        )}
        {items.length > 0 && (
          <div className="wg-rows-panel">
            {items.map((item) => (
              <ResourceRow
                key={item.id}
                href={'/apps/backup-storage/' + item.id + '/edit/'}
                title={item.name}
                detail={`${item.endpoint || 'Amazon S3'} · ${item.bucket}${item.prefix ? '/' + item.prefix : ''}`}
                trailing={
                  <WaggleGroup gap="xs">
                    <StatusBadge state={item.configured ? 'ready' : 'pending'} label={item.configured ? 'Configured' : 'Incomplete'} />
                    <WaggleButton component="a" href={'/apps/backup-storage/' + item.id + '/edit/'} variant="default" size="xs">Edit</WaggleButton>
                  </WaggleGroup>
                }
              />
            ))}
          </div>
        )}
      </WaggleStack>
    );
  }

  return (
    <WaggleStack gap="lg">
      <PageHeader
        eyebrow="Operate / Backups"
        title={editing ? 'Edit S3 connection' : 'Add S3 connection'}
        description="Credentials are encrypted at rest and are never displayed again."
        actions={<WaggleButton component="a" href="/apps/backup-storage/" variant="default">All S3 connections</WaggleButton>}
      />
      {(problem || error) && <WaggleAlert color="red">{problem || error?.message}</WaggleAlert>}
      {editing && !initial && !error && <LoadingState label="Loading S3 connection" rows={3} />}
      {editing && !initial && error && <ErrorState title="S3 connection could not load" description={error.message} onRetry={reload} />}
      {(!editing || initial) && (
        <FormSection title="S3 connection" description="Use a bucket dedicated to Waggle backups when possible.">
          <form
            className="wg-form"
            onChange={() => setDirty(true)}
            onSubmit={(event) => { event.preventDefault(); void save(event.currentTarget); }}
          >
            <WaggleStack gap="sm">
              <WaggleTextInput name="name" label="Name" description="A label shown when choosing a backup destination." required defaultValue={initial?.name} placeholder="Production backups" />
              <WaggleTextInput name="endpoint" label="S3 endpoint" description="Leave blank for Amazon S3; otherwise enter the provider endpoint URL." defaultValue={initial?.endpoint} placeholder="https://s3.example.com" />
              <WaggleTextInput name="bucket" label="Bucket" description="Bucket that receives backup archives." required defaultValue={initial?.bucket} placeholder="waggle-backups" />
              <WaggleTextInput name="region" label="Region" description="S3 region used to sign requests." defaultValue={initial?.region || 'us-east-1'} placeholder="us-east-1" />
              <WaggleTextInput name="prefix" label="Object key prefix" description="Optional folder-like prefix for uploaded archives." defaultValue={initial?.prefix} placeholder="database-backups" />
              <WaggleTextInput name="access_key_id" label="Access key ID" description="Access key with permission to write and read this bucket." required defaultValue={initial?.access_key_id} placeholder="AKIA…" />
              <WagglePasswordInput name="secret_access_key" label="Secret access key" description={editing ? 'Leave blank to keep the encrypted secret.' : 'Stored encrypted and never shown after saving.'} autoComplete="new-password" placeholder="Secret access key" />
              <WaggleCheckbox name="path_style" label="Use path-style addressing" defaultChecked={initial?.path_style} description="Enable this for S3-compatible providers that require bucket names in the URL path." />
              <FormActions>
                <WaggleButton type="submit" loading={busy} disabled={busy}>{editing ? 'Save connection' : 'Add connection'}</WaggleButton>
                {editing && <WaggleButton variant="default" color="red" onClick={() => setRemoveOpen(true)} disabled={busy}>Remove connection</WaggleButton>}
              </FormActions>
            </WaggleStack>
          </form>
        </FormSection>
      )}
      <ConfirmDialog
        opened={removeOpen}
        onClose={() => setRemoveOpen(false)}
        onConfirm={() => void remove()}
        title={`Remove ${initial?.name ?? 'S3 connection'}?`}
        description="Existing backup archives remain in the bucket, but scheduled uploads using this connection will stop until a different destination is selected."
        confirmLabel="Remove connection"
      />
    </WaggleStack>
  );
}
