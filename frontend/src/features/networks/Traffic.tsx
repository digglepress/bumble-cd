import { useState } from 'react';
import { z } from 'zod';
import { request, useResource } from '@/lib/api/client';
import {
  BumbleCDAccordion, BumbleCDAlert, BumbleCDBadge, BumbleCDButton, BumbleCDCheckbox, BumbleCDGroup,
  BumbleCDNumberInput, BumbleCDPasswordInput, BumbleCDSelect, BumbleCDSimpleGrid,
  BumbleCDStack, BumbleCDText, BumbleCDTextarea, BumbleCDTextInput, ErrorState, LoadingState,
} from '@/ui';

const privateSchema = z.object({
  alias: z.string().default(''), alternate: z.number().nullable().default(null),
  tls: z.boolean().default(false), sticky: z.boolean().default(false), weight: z.number().default(0),
});
const headers = z.record(z.string(), z.string()).default({});
const gatewaySchema = z.object({
  allow: z.string().array().default([]), deny: z.string().array().default([]),
  origins: z.string().array().default([]), request: headers, response: headers,
  username: z.string().default(''), rate: z.number().default(0), limit: z.number().default(0),
  maintenance: z.boolean().default(false), breaker: z.boolean().default(false),
  percent: z.number().default(10), mirror: z.number().nullable().default(null),
});
const schema = z.object({
  sections: z.enum(['private', 'gateway']).array(), revision: z.number(), status: z.string(),
  certificate: z.string().optional(), enabled: z.string().array(), peers: z.array(z.object({ id: z.number(), name: z.string() })),
  private: privateSchema.optional(), gateway: gatewaySchema.optional(),
});
type Data = z.infer<typeof schema>;
type Props = { path: string; csrf: string };
const cols = { base: 1, sm: 2, lg: 3 };
const lines = (headers: Record<string, string>) => Object.entries(headers).map(([k, v]) => k + ': ' + v).join('\n');

export function readHeaders(text: string) {
  const result = new Map<string, string>();
  for (const line of text.split('\n').filter(v => v.trim())) {
    const index = line.indexOf(':');
    const name = line.slice(0, index).trim();
    if (index < 1 || !name || result.has(name)) throw new Error('Enter one unique header per line in Name: Value format.');
    result.set(name, line.slice(index + 1).trim());
  }
  return Object.fromEntries(result);
}

function Editor({ path, csrf, data, reload }: Props & { data: Data; reload: () => void }) {
  const [p, setPrivate] = useState(data.private ?? privateSchema.parse({}));
  const [g, setGateway] = useState(data.gateway ?? gatewaySchema.parse({}));
  const [renew, setRenew] = useState(false);
  const [password, setPassword] = useState('');
  const [confirmed, setConfirmed] = useState(false);
  const [requestText, setRequestText] = useState(lines(g.request));
  const [responseText, setResponseText] = useState(lines(g.response));
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [disable, setDisable] = useState('');
  const peers = data.peers.map(peer => ({ value: String(peer.id), label: peer.name }));

  async function save(section: 'private' | 'gateway', remove = false) {
    if (busy) return;
    setBusy(section);
    setError('');
    try {
      const settings = remove ? {} : section === 'private' ? { ...p, renew } : {
        ...g, password, confirmed, request: readHeaders(requestText), response: readHeaders(responseText),
        ...Object.fromEntries((['origins', 'allow', 'deny'] as const).map(key => [key, g[key].map(v => v.trim()).filter(Boolean)])),
      };
      await request(path, schema, undefined, { body: { section, settings, revision: data.revision }, csrf });
      reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Unable to save traffic settings.');
    } finally {
      setBusy('');
    }
  }

  const actions = (section: 'private' | 'gateway', label: string) => <BumbleCDStack gap="xs">
    {error && <BumbleCDAlert color="red">{error}</BumbleCDAlert>}
    {disable === section && <BumbleCDAlert color="yellow">
      {section === 'private' ? 'Remove the alias, proxy settings and certificate?' : 'Remove all gateway rules, including authentication and IP restrictions?'}
    </BumbleCDAlert>}
    <BumbleCDGroup justify="flex-end">
      {disable === section ? <>
        <BumbleCDButton variant="default" onClick={() => setDisable('')}>Cancel</BumbleCDButton>
        <BumbleCDButton color="red" loading={busy === section} onClick={() => void save(section, true)}>Confirm removal</BumbleCDButton>
      </> : <>
        {data.enabled.includes(section) && <BumbleCDButton color="red" variant="default" onClick={() => setDisable(section)}>Disable {label}</BumbleCDButton>}
        <BumbleCDButton type="submit" loading={busy === section}>Save {label}</BumbleCDButton>
      </>}
    </BumbleCDGroup>
  </BumbleCDStack>;

  return <BumbleCDStack>
    <BumbleCDGroup justify="space-between">
      <BumbleCDGroup gap="xs">
        <BumbleCDText size="sm">Revision {data.revision}</BumbleCDText>
        <BumbleCDBadge variant="dot" color={data.status === 'Configured' ? 'green' : 'gray'}>{data.status.split('.')[0]}</BumbleCDBadge>
      </BumbleCDGroup>
      <BumbleCDButton variant="default" onClick={reload}>Refresh status</BumbleCDButton>
    </BumbleCDGroup>
    <BumbleCDText size="sm">Save each section before switching. Changes take effect during reconciliation. Keep recovery active for endpoint updates.</BumbleCDText>
    <BumbleCDAccordion variant="separated" defaultValue={data.sections[0]} onChange={() => { setError(''); setDisable(''); }}>
      {data.sections.includes('private') && <BumbleCDAccordion.Item value="private">
        <BumbleCDAccordion.Control>Private load balancer</BumbleCDAccordion.Control>
        <BumbleCDAccordion.Panel>
          <form onSubmit={e => { e.preventDefault(); void save('private'); }}>
            <BumbleCDStack>
              <BumbleCDText size="sm">Adds an internal HTTP endpoint on the default network. Existing service addresses remain available.</BumbleCDText>
              <BumbleCDSimpleGrid cols={cols}>
                <BumbleCDTextInput label="Private DNS alias" required placeholder="api.internal" value={p.alias}
                  description={p.tls ? 'HTTPS on port 8443' : 'HTTP on port 8080'} onChange={e => setPrivate({ ...p, alias: e.currentTarget.value })} />
                <BumbleCDSelect label="Alternate service" clearable placeholder="Primary only" searchable={peers.length > 15}
                  description="From this environment" data={peers} value={p.alternate ? String(p.alternate) : null}
                  onChange={v => setPrivate({ ...p, alternate: v ? Number(v) : null, weight: v ? p.weight || 10 : 0 })} />
                {p.alternate && <BumbleCDNumberInput label="Alternate traffic" description="Share across healthy replicas" suffix="%"
                  min={1} max={99} hideControls allowDecimal={false} value={p.weight}
                  onChange={v => setPrivate({ ...p, weight: Number(v) })} />}
              </BumbleCDSimpleGrid>
              <BumbleCDSimpleGrid cols={cols}>
                <BumbleCDCheckbox label="Session affinity" description="Keep a client on one replica using a cookie."
                  checked={p.sticky} onChange={e => setPrivate({ ...p, sticky: e.currentTarget.checked })} />
                <BumbleCDCheckbox label="Internal TLS" description="Trust the generated certificate on each client."
                  checked={p.tls} onChange={e => setPrivate({ ...p, tls: e.currentTarget.checked })} />
                {p.tls && data.certificate && <BumbleCDCheckbox label="Rotate certificate" description="Clients will need the new certificate."
                  checked={renew} onChange={e => setRenew(e.currentTarget.checked)} />}
              </BumbleCDSimpleGrid>
              {data.certificate && <BumbleCDTextarea label="Public certificate (PEM)" readOnly autosize minRows={3} maxRows={6} value={data.certificate} />}
              {actions('private', 'load balancer')}
            </BumbleCDStack>
          </form>
        </BumbleCDAccordion.Panel>
      </BumbleCDAccordion.Item>}
      {data.sections.includes('gateway') && <BumbleCDAccordion.Item value="gateway">
        <BumbleCDAccordion.Control>API gateway</BumbleCDAccordion.Control>
        <BumbleCDAccordion.Panel>
          <form onSubmit={e => { e.preventDefault(); void save('gateway'); }}>
            <BumbleCDStack>
              <BumbleCDText size="sm">Applies to all deployed domains. Use one address, range or origin per line. Leave limits at zero to disable them.</BumbleCDText>
              <BumbleCDSimpleGrid cols={cols}>
                {(['allow', 'deny', 'origins'] as const).map((key, i) => <BumbleCDTextarea key={key}
                  label={['Allowed IPs and CIDRs', 'Denied IPs and CIDRs', 'CORS origins'][i]} autosize minRows={3} maxRows={8}
                  placeholder={['192.0.2.0/24', '192.0.2.4', 'https://app.example.org'][i]} value={g[key].join('\n')}
                  onChange={e => setGateway({ ...g, [key]: e.currentTarget.value.split('\n') })} />)}
              </BumbleCDSimpleGrid>
              <BumbleCDSimpleGrid cols={{ base: 1, sm: 2 }}>
                <BumbleCDNumberInput label="Requests per second" hideControls min={0} max={100000} allowDecimal={false}
                  value={g.rate} onChange={v => setGateway({ ...g, rate: Number(v) })} />
                <BumbleCDNumberInput label="Maximum body size" suffix=" KiB" hideControls min={0} max={1048576} allowDecimal={false}
                  value={g.limit} onChange={v => setGateway({ ...g, limit: Number(v) })} />
                <BumbleCDTextInput label="Basic auth username" description="Clear to remove authentication." placeholder="Username"
                  autoComplete="off" value={g.username} onChange={e => setGateway({ ...g, username: e.currentTarget.value })} />
                <BumbleCDPasswordInput label="New password" description="Leave blank to keep the current password." placeholder="12 to 72 bytes"
                  autoComplete="new-password" value={password} onChange={e => setPassword(e.currentTarget.value)} />
                <BumbleCDCheckbox label="Circuit breaker" description="Pause traffic when over half of responses are server errors."
                  checked={g.breaker} onChange={e => setGateway({ ...g, breaker: e.currentTarget.checked })} />
                <BumbleCDCheckbox label="Maintenance page" description="Return HTTP 503 on public domains."
                  checked={g.maintenance} onChange={e => setGateway({ ...g, maintenance: e.currentTarget.checked })} />
              </BumbleCDSimpleGrid>
              <BumbleCDSimpleGrid cols={{ base: 1, sm: 2 }}>
                <BumbleCDTextarea label="Request headers" autosize minRows={3} maxRows={8} placeholder="X-Region: west" value={requestText} onChange={e => setRequestText(e.currentTarget.value)} />
                <BumbleCDTextarea label="Response headers" autosize minRows={3} maxRows={8} placeholder="Cache-Control: no-store" value={responseText} onChange={e => setResponseText(e.currentTarget.value)} />
              </BumbleCDSimpleGrid>
              <BumbleCDSimpleGrid cols={cols}>
                <BumbleCDSelect label="Mirror service" data={peers} clearable searchable={peers.length > 15} placeholder="No mirror"
                  value={g.mirror ? String(g.mirror) : null} onChange={v => { setConfirmed(false); setGateway({ ...g, mirror: v ? Number(v) : null }); }} />
                {g.mirror && <BumbleCDNumberInput label="Mirrored traffic" suffix="%" hideControls min={1} max={100} allowDecimal={false}
                  value={g.percent} onChange={v => setGateway({ ...g, percent: Number(v) })} />}
                {g.mirror && <BumbleCDCheckbox required label="Confirm request sharing" description="Copies can contain credentials, cookies and query data, and can trigger writes."
                  checked={confirmed} onChange={e => setConfirmed(e.currentTarget.checked)} />}
              </BumbleCDSimpleGrid>
              {actions('gateway', 'gateway')}
            </BumbleCDStack>
          </form>
        </BumbleCDAccordion.Panel>
      </BumbleCDAccordion.Item>}
    </BumbleCDAccordion>
  </BumbleCDStack>;
}

function Settings({ path, csrf }: Props) {
  const { data, error, loading, reload } = useResource(path, schema);
  if (loading) return <LoadingState label="Loading traffic settings" />;
  if (!data || error) return <ErrorState title="Traffic settings unavailable" description={error?.message} onRetry={reload} />;
  return <Editor key={data.revision} path={path} csrf={csrf} data={data} reload={reload} />;
}

export function Traffic({ csrf, path }: Props) {
  const [open, setOpen] = useState(false);
  return <BumbleCDAccordion variant="separated" onChange={v => setOpen(!!v)}>
    <BumbleCDAccordion.Item value="traffic">
      <BumbleCDAccordion.Control>Private routing and API gateway</BumbleCDAccordion.Control>
      <BumbleCDAccordion.Panel>{open && <Settings csrf={csrf} path={path} />}</BumbleCDAccordion.Panel>
    </BumbleCDAccordion.Item>
  </BumbleCDAccordion>;
}
