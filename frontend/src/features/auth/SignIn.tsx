import { Link } from 'react-router-dom';
import { useState, type FormEvent } from 'react';
import { ArrowLeft, ArrowRight, Check, LockKeyhole } from 'lucide-react';
import { z } from 'zod';

import type { Bootstrap } from '@/lib/api/contracts';
import { WaggleMark, WaggleWordmark } from '@/ui/brand';
import { AuthProductPanel } from './AuthProductPanel';
import {
  WaggleAlert, WaggleButton, WagglePasswordInput, WaggleProgress, WaggleText,
  WaggleTextInput,
} from '@/ui';

const usernameSchema = z.string().trim().min(1, 'Enter your username.');
const passwordSchema = z.string().min(1, 'Enter your password.');

type Step = 1 | 2;

export function SignIn({
  bootstrap,
  scheme,
  onToggleScheme,
}: {
  bootstrap: Bootstrap;
  scheme: 'light' | 'dark';
  onToggleScheme: () => void;
}) {
  const [step, setStep] = useState<Step>(1);
  const [username, setUsername] = useState('');
  const [clientError, setClientError] = useState<string | null>(null);

  function validateBeforeSubmit(event: FormEvent<HTMLFormElement>) {
    const form = new FormData(event.currentTarget);
    const candidateUsername = String(form.get('username') ?? username);

    if (step === 1) {
      const result = usernameSchema.safeParse(candidateUsername);
      if (!result.success) {
        event.preventDefault();
        setClientError(result.error.issues[0]?.message ?? 'Enter your username.');
        return;
      }
      event.preventDefault();
      setUsername(result.data);
      setClientError(null);
      setStep(2);
      return;
    }

    const result = passwordSchema.safeParse(form.get('password'));
    if (!result.success) {
      event.preventDefault();
      setClientError(result.error.issues[0]?.message ?? 'Enter your password.');
      return;
    }
    setClientError(null);
  }

  const errorMessage = clientError ?? (bootstrap.loginError ? 'Username and password did not match.' : null);
  const progress = step === 1 ? 50 : 100;

  return (
    <div className="wg-auth" data-enter="auth-shell">
      <a className="wg-skip" href="#auth-main">Skip to content</a>

      <div className="wg-auth-shell">
        <main id="auth-main" className="wg-auth-form-panel" tabIndex={-1}>
          <div className="wg-auth-brandbar">
            <Link className="wg-auth-brand" to="/" aria-label="Waggle home">
              <WaggleMark size={27} />
              <WaggleWordmark compact />
            </Link>
            <span className="wg-auth-version">v{bootstrap.version}</span>
          </div>

          <div className="wg-auth-form-wrap">
            <WaggleText className="wg-auth-kicker">Waggle control plane</WaggleText>
            <h1 className="wg-auth-title">Welcome back</h1>
            <WaggleText className="wg-auth-lede">
              Sign in to deploy services, inspect workloads, and manage your Swarm cluster.
            </WaggleText>

            <div className="wg-auth-progress" aria-label={`Authentication progress: step ${step} of 2`}>
              <div className="wg-auth-progress-meta">
                <WaggleText component="span">Authentication</WaggleText>
                <WaggleText component="span">Step {step} of 2 ({progress}%)</WaggleText>
              </div>
              <WaggleProgress value={progress} size={5} radius="xl" aria-label={`${progress}% complete`} />
            </div>

            {errorMessage && (
              <WaggleAlert color="red" role="alert">
                {errorMessage}
              </WaggleAlert>
            )}

            <form className="wg-auth-form" method="post" action={bootstrap.login} noValidate onSubmit={validateBeforeSubmit}>
              <input type="hidden" name="csrfmiddlewaretoken" value={bootstrap.csrf} />
              <input type="hidden" name="next" value={bootstrap.next} />

              {step === 1 ? (
                <WaggleTextInput
                  label="Username"
                  name="username"
                  value={username}
                  onChange={(event) => setUsername(event.currentTarget.value)}
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  autoFocus
                  error={clientError?.toLowerCase().includes('username') ? clientError : undefined}
                />
              ) : (
                <>
                  <WaggleTextInput
                    label="Username"
                    value={username}
                    readOnly
                    rightSectionWidth={72}
                    rightSection={<button type="button" className="wg-auth-change" onClick={() => { setStep(1); setClientError(null); }}>Change</button>}
                  />
                  <input type="hidden" name="username" value={username} />
                  <WagglePasswordInput
                    label="Password"
                    name="password"
                    autoComplete="current-password"
                    required
                    autoFocus
                    error={clientError?.toLowerCase().includes('password') ? clientError : undefined}
                  />
                </>
              )}

              <WaggleButton
                type="submit"
                fullWidth
                className="wg-auth-submit"
                rightSection={step === 1 ? <ArrowRight size={16} aria-hidden="true" /> : <Check size={16} aria-hidden="true" />}
              >
                {step === 1 ? 'Continue' : 'Sign in'}
              </WaggleButton>

              {step === 2 && (
                <button type="button" className="wg-auth-back" onClick={() => { setStep(1); setClientError(null); }}>
                  <ArrowLeft size={14} aria-hidden="true" /> Back
                </button>
              )}
            </form>

            <WaggleText className="wg-auth-form-status" role="status" aria-live="polite">
              <LockKeyhole size={14} aria-hidden="true" /> Your session stays on this Waggle host.
            </WaggleText>
          </div>

          <WaggleText className="wg-auth-foot">Self-hosted control plane · Apache-2.0</WaggleText>
        </main>

        <AuthProductPanel scheme={scheme} onToggleScheme={onToggleScheme} />
      </div>
    </div>
  );
}
