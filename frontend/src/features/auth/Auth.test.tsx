// @vitest-environment jsdom
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';

import { renderPage } from '@/test/render';

it('posts federated login through a dedicated CSRF protected form', () => {
  renderPage('/login/', { screen: 'login', identityProviders: [{ label: 'Google', url: '/login/google/start/' }] });
  const form = screen.getByRole('button', { name: 'Continue with Google' }).closest('form')!;
  expect(form).toHaveAttribute('method', 'post');
  expect(form).toHaveAttribute('action', '/login/google/start/');
  expect(new FormData(form).get('csrfmiddlewaretoken')).toBe('masked-token');
});

it('shows both editable credentials and a single submit action on load', () => {
  renderPage('/login/', { screen: 'login', next: '/apps/' });
  const username = screen.getByRole('textbox', { name: /Username/ });
  const password = screen.getByLabelText(/^Password/);
  expect(username).toHaveAttribute('autocomplete', 'username');
  expect(username).not.toHaveAttribute('readonly');
  expect(password).toHaveAttribute('autocomplete', 'current-password');
  expect(password).toHaveAttribute('type', 'password');
  expect(screen.getByRole('button', { name: 'Sign in' })).toHaveAttribute('type', 'submit');
  expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
  const fields = new FormData(username.closest('form')!);
  expect(fields.get('next')).toBe('/apps/');
  expect(fields.get('csrfmiddlewaretoken')).toBe('masked-token');
});

it('validates both fields and keeps the username when the password is missing', async () => {
  const user = userEvent.setup();
  renderPage('/login/', { screen: 'login' });
  const submit = screen.getByRole('button', { name: 'Sign in' });
  await user.click(submit);
  expect(screen.getByText('Enter your username.')).toBeVisible();
  expect(screen.getByText('Enter your password.')).toBeVisible();
  const username = screen.getByRole('textbox', { name: /Username/ });
  expect(username).toHaveFocus();
  await user.type(username, 'tester');
  await user.click(submit);
  expect(username).toHaveValue('tester');
  expect(screen.queryByText('Enter your username.')).toBeNull();
  expect(screen.getByLabelText(/^Password/)).toHaveFocus();
});

it('requests the setup token only when required', () => {
  renderPage('/setup/', { screen: 'setup', setup: { tokenRequired: true, email: '', username: 'admin', errors: {} } });
  expect(screen.getByLabelText(/Setup token/)).toBeRequired();
});

it('prevents creating an owner when the passwords differ', async () => {
  const user = userEvent.setup();
  renderPage('/setup/', { screen: 'setup', setup: { tokenRequired: false, email: '', username: 'admin', errors: {} } });
  await user.type(screen.getByLabelText(/^Password/), 'a-strong-pass');
  await user.type(screen.getByLabelText(/^Confirm password/), 'a-different-pass');
  await user.click(screen.getByRole('button', { name: 'Create administrator' }));
  expect(screen.getByRole('alert')).toHaveTextContent('Passwords do not match.');
});

it('renders setup errors returned by Django', () => {
  renderPage('/setup/', { screen: 'setup', setup: {
    tokenRequired: false, username: 'admin', email: '', errors: { password: ['Password is too common.'] },
  } });
  expect(screen.getByRole('alert')).toHaveTextContent('Password is too common.');
});

it('rejects a mismatched password change before sending it', async () => {
  const user = userEvent.setup();
  renderPage('/password/change/', { screen: 'account' });
  await user.type(screen.getByLabelText(/^Current password/), 'old-password');
  await user.type(screen.getByLabelText(/^New password/), 'new-password');
  await user.type(screen.getByLabelText(/^Confirm new password/), 'other-password');
  await user.click(screen.getByRole('button', { name: /Update password/ }));
  expect(screen.getByRole('alert')).toHaveTextContent('The new passwords do not match.');
});
