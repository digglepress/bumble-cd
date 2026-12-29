import { useState } from 'react';
import { z } from 'zod';
import {
  BumbleCDAlert, BumbleCDButton, BumbleCDGroup, BumbleCDPasswordInput,
  BumbleCDStack, BumbleCDTextInput,
} from '@/ui';

const status = z.object({ passkey: z.boolean(), totp: z.boolean() });
async function post(csrf: string, body: Record<string, unknown>) {
  const response = await fetch('/login/device/', {
    method: 'POST', headers: { 'X-CSRFToken': csrf, 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!response.ok) throw new Error('Check your password and authenticator code, then try again.');
  return response.json();
}

export function PasskeyLogin({ csrf, code }: { csrf: string; code: string }) {
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  if (!window.isSecureContext || !window.PublicKeyCredential?.parseRequestOptionsFromJSON) return null;
  async function signIn() {
    setBusy(true);
    try {
      const options = await post(csrf, { action: 'signin' });
      const response = await navigator.credentials.get({
        publicKey: PublicKeyCredential.parseRequestOptionsFromJSON(options.publicKey),
      });
      await post(csrf, { action: 'verify', response, code });
      window.location.assign('/');
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  return <>
    <BumbleCDButton mt="sm" fullWidth loading={busy} variant="default" onClick={() => void signIn()}>Use a passkey</BumbleCDButton>
    {error && <BumbleCDAlert color="red">Check your passkey and include an authenticator code if enabled.</BumbleCDAlert>}
  </>;
}

export function Devices({ csrf }: { csrf: string }) {
  const [state, setState] = useState<z.infer<typeof status>>();
  const [password, setPassword] = useState('');
  const [code, setCode] = useState('');
  const [secret, setSecret] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  if (!window.isSecureContext) return null;
  async function run(action: string) {
    setBusy(true);
    setError('');
    try {
      if (action !== 'status') {
        const result = await post(csrf, { action, password, code });
        if (action === 'setup') {
          setSecret(z.string().parse(result.secret));
          return;
        }
        if (action === 'register') {
          const response = await navigator.credentials.create({
            publicKey: PublicKeyCredential.parseCreationOptionsFromJSON(result.publicKey),
          });
          await post(csrf, { action: 'finish', password, response });
        }
        setPassword('');
        setSecret('');
        setCode('');
      }
      setState(status.parse(await post(csrf, { action: 'status' })));
    } catch {
      setError('Unable to complete this action. Use HTTPS and check your credentials.');
    } finally {
      setBusy(false);
    }
  }
  return <BumbleCDStack gap="sm" mt="md">
    {error && <BumbleCDAlert color="red">{error}</BumbleCDAlert>}
    {!state ? <BumbleCDButton variant="default" loading={busy} onClick={() => void run('status')}>Manage sign-in methods</BumbleCDButton>
      : <>
        <BumbleCDPasswordInput label="Confirm your password" autoComplete="current-password" value={password}
          onChange={e => setPassword(e.currentTarget.value)} />
        {secret && <BumbleCDTextInput label="Enter this key in your authenticator" readOnly value={secret} />}
        {(secret || state.totp) && <BumbleCDTextInput label="Authenticator code" autoComplete="one-time-code"
          value={code} onChange={e => setCode(e.currentTarget.value)} />}
        <BumbleCDGroup>
          <BumbleCDButton disabled={busy || !password} onClick={() => void run(state.totp ? 'disable' : secret ? 'enable' : 'setup')}>
            {state.totp ? 'Disable two-factor login' : secret ? 'Verify code' : 'Set up two-factor login'}
          </BumbleCDButton>
          {!secret && <BumbleCDButton disabled={busy || !password} variant="default" onClick={() => void run(state.passkey ? 'remove' : 'register')}>
            {state.passkey ? 'Remove passkey' : 'Add passkey'}
          </BumbleCDButton>}
          <BumbleCDButton disabled={busy} variant="subtle" onClick={() => {
            setSecret(''); setCode(''); setPassword(''); setState(undefined);
          }}>Close</BumbleCDButton>
        </BumbleCDGroup>
      </>}
  </BumbleCDStack>;
}
